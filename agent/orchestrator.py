"""
agent/orchestrator.py — Dynamic Agent Control Loop & Lifecycle Coordinator

WHAT:  Executes the bounded Reason -> Tool Call -> Observe -> Persist State loop
       for every user/stakeholder message, enforces workflow transitions and
       token/step budgets, handles LLM JSON recovery retries, and coordinates
       post-approval ticketing and feedback learning.
WHY:   Avoids hardcoded scenario-specific scripts: every request enters the same
       loop, inspects persistent `CaseContext`, executes audited tools via
       `ToolRegistry`, and updates case state only through `workflows.yaml`.
HOW:   1. Ingests message + extracts facts (`ContextManager`).
       2. Loops up to `max_agent_steps_per_turn`: selects `fast` tier for initial
          screening and `reasoning` tier once investigating/drafting/resolving.
       3. Recovers cleanly from simulated/real LLM invalid JSON or tool errors.
       4. Persists assistant reply, open questions, hypotheses, assumptions,
          token/cost telemetry, and valid state transitions.
"""

from __future__ import annotations

from typing import Any

from agent.llm_client import LLMDecision, LLMRouter
from core.config_loader import ConfigStore
from core.context_manager import ContextManager
from core.rbac import PolicyGuard
from storage.database import DatabaseRepository, short_id
from storage.knowledge import KnowledgeService
from tools.platform_tools import build_tool_registry
from tools.registry import ToolRegistry, ToolSpec


class AgentOrchestrator:
    """Core stateful agent orchestrator tying tools, RBAC, memory, and LLM routing together."""

    def __init__(
        self,
        repo: DatabaseRepository,
        kb: KnowledgeService,
        config: ConfigStore,
        guard: PolicyGuard,
        registry: ToolRegistry,
        llm: LLMRouter,
    ) -> None:
        self.repo = repo
        self.kb = kb
        self.config = config
        self.guard = guard
        self.registry = registry
        self.llm = llm
        self.ctx_mgr = ContextManager(repo, config)
        self._register_decision_lock_tool()

    def _register_decision_lock_tool(self) -> None:
        """Register agreed-decision locking tool bound to repo."""

        def _lock_decision(
            case_id: str, topic: str, statement: str, agreed_by: str, agreed_role: str
        ) -> dict[str, Any]:
            return self.repo.add_agreed_decision(
                case_id=case_id,
                topic=topic,
                statement=statement,
                agreed_by=agreed_by,
                agreed_role=agreed_role,
            )

        self.registry.register(
            ToolSpec(
                name="lock_agreed_decision",
                description="Persist an agreed requirement decision as LOCKED so conflicting inputs cannot silently overwrite it.",
                permission="draft_prd",
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "case_id": {"type": "string"},
                        "topic": {"type": "string"},
                        "statement": {"type": "string"},
                        "agreed_by": {"type": "string"},
                        "agreed_role": {"type": "string"},
                    },
                    "required": ["case_id", "topic", "statement", "agreed_by", "agreed_role"],
                },
                handler=_lock_decision,
            )
        )

    def create_and_run_case(
        self,
        title: str,
        description: str,
        requester_id: str,
        actor_role: str = "requester",
    ) -> dict[str, Any]:
        """Create a new case (RBAC checked) and run the first autonomous turn."""
        trace_id = short_id("TRC")
        self.guard.require_permission(requester_id, actor_role, "create_case", trace_id=trace_id)
        sla_hours = int(self.config.workflows().get("sla_hours", {}).get("CLARIFYING", 24))
        case = self.repo.create_case(title=title, description=description, requester_id=requester_id, sla_hours=sla_hours)
        self.ctx_mgr.ingest_user_facts(case["id"], requester_id, actor_role, description)
        self.repo.log_audit(
            trace_id=trace_id,
            case_id=case["id"],
            actor_id=requester_id,
            actor_role=actor_role,
            event_type="case_created",
            payload={"title": title},
        )
        return self.process_turn(case["id"], trace_id=trace_id)

    def post_user_message(
        self,
        case_id: str,
        sender_id: str,
        sender_role: str,
        content: str,
        thread_type: str = "requester",
    ) -> dict[str, Any]:
        """Append a message from a requester or stakeholder and advance the agent."""
        trace_id = short_id("TRC")
        self.guard.require_permission(sender_id, sender_role, "post_message", trace_id=trace_id, case_id=case_id)
        self.repo.add_message(
            case_id=case_id,
            sender_id=sender_id,
            sender_role=sender_role,
            content=content,
            thread_type=thread_type,
        )
        self.ctx_mgr.ingest_user_facts(case_id, sender_id, sender_role, content)
        return self.process_turn(case_id, trace_id=trace_id)

    def process_turn(self, case_id: str, trace_id: str | None = None) -> dict[str, Any]:
        """Run bounded dynamic reasoning loop until agent emits a user-facing response or hits budget."""
        trace_id = trace_id or short_id("TRC")
        budgets = self.config.workflows().get("budgets", {})
        max_steps = int(budgets.get("max_agent_steps_per_turn", 8))
        token_budget = int(budgets.get("case_token_budget", 60000))
        tools_schema = self.registry.describe_for_llm()
        observations: list[dict[str, Any]] = []

        case = self.repo.get_case(case_id)
        if not case:
            raise ValueError(f"Case {case_id} not found")

        if case["total_tokens"] >= token_budget:
            self._transition_state(case_id, "ESCALATED", "engineer", trace_id)
            self.repo.add_message(
                case_id,
                "agent",
                "agent_service",
                "Case token budget exceeded; escalating to human owner with existing context.",
                thread_type="requester",
            )
            return self.repo.get_case_bundle(case_id)  # type: ignore[return-value]

        final_decision: LLMDecision | None = None
        for step_idx in range(max_steps):
            prompt_ctx = self.ctx_mgr.build_prompt_context(case_id)
            tier = "fast" if step_idx == 0 else "reasoning"

            # Up to 1 JSON recovery retry if LLM returns malformed JSON
            decision: LLMDecision | None = None
            for attempt in range(2):
                try:
                    decision = self.llm.next_step(prompt_ctx, observations, tools_schema, tier=tier)
                    break
                except Exception as exc:
                    self.repo.log_audit(
                        trace_id=trace_id,
                        case_id=case_id,
                        actor_id="agent",
                        actor_role="agent_service",
                        event_type="llm_parse_retry",
                        model_tier=tier,
                        payload={"step": step_idx, "attempt": attempt, "error": str(exc)},
                    )
                    if attempt == 1:
                        self._transition_state(case_id, "ESCALATED", "engineer", trace_id)
                        self.repo.add_message(
                            case_id,
                            "agent",
                            "agent_service",
                            f"Agent encountered repeated reasoning error ({exc}); escalated safely preserving case state.",
                            thread_type="requester",
                        )
                        return self.repo.get_case_bundle(case_id)  # type: ignore[return-value]

            assert decision is not None
            self.repo.add_case_usage(case_id, decision.tokens_used, decision.cost_usd, decision.latency_ms)
            self.repo.log_audit(
                trace_id=trace_id,
                case_id=case_id,
                actor_id="agent",
                actor_role="agent_service",
                event_type="agent_step",
                model_tier=decision.model_tier,
                latency_ms=decision.latency_ms,
                tokens_used=decision.tokens_used,
                cost_usd=decision.cost_usd,
                payload={"step": step_idx, "action": decision.action, "thought": decision.thought, "tool": decision.tool_name},
            )

            if decision.action == "call_tool" and decision.tool_name:
                if decision.tool_name in {"read_code", "run_repro", "propose_and_test_patch"}:
                    curr = self.repo.get_case(case_id)
                    if curr and curr["status"] in {"INTAKE", "CLARIFYING"}:
                        self._transition_state(case_id, "INVESTIGATING", "agent_service", trace_id)
                elif decision.tool_name == "draft_or_update_prd":
                    curr = self.repo.get_case(case_id)
                    if curr and curr["status"] in {"INTAKE", "CLARIFYING"}:
                        self._transition_state(case_id, "SPECIFYING", "agent_service", trace_id)

                tool_res = self.registry.execute(
                    tool_name=decision.tool_name,
                    args=decision.arguments or {},
                    actor_id="agent",
                    actor_role="agent_service",
                    trace_id=trace_id,
                    case_id=case_id,
                )
                observations.append({"tool": decision.tool_name, "args": decision.arguments or {}, "result": tool_res})
                # Graceful tool error recovery: if a critical DB/log tool times out, inform user cleanly or fall back
                if not tool_res["ok"] and tool_res.get("error_type") == "execution_error":
                    self._transition_state(case_id, "ESCALATED", "engineer", trace_id)
                    self.repo.add_message(
                        case_id,
                        "agent",
                        "agent_service",
                        (
                            f"Tool `{decision.tool_name}` failed during autonomous investigation "
                            f"({tool_res.get('error')}). Case has been escalated safely with partial audit state."
                        ),
                        thread_type="requester",
                    )
                    return self.repo.get_case_bundle(case_id)  # type: ignore[return-value]
                continue

            final_decision = decision
            break

        if not final_decision:
            self._transition_state(case_id, "ESCALATED", "engineer", trace_id)
            self.repo.add_message(
                case_id,
                "agent",
                "agent_service",
                f"Reached maximum reasoning step budget ({max_steps}) without closure; escalated to human owner.",
                thread_type="requester",
            )
            return self.repo.get_case_bundle(case_id)  # type: ignore[return-value]

        # Persist structured context updates (questions, challenged assumptions, hypotheses)
        if any(
            x is not None
            for x in [
                final_decision.open_questions,
                final_decision.assumptions_challenged,
                final_decision.hypotheses,
            ]
        ):
            self.repo.update_case_context(
                case_id,
                open_questions=final_decision.open_questions,
                assumptions_challenged=final_decision.assumptions_challenged,
                hypotheses=final_decision.hypotheses,
            )

        if final_decision.new_status:
            self._transition_state(case_id, final_decision.new_status, final_decision.waiting_on_role, trace_id)

        if final_decision.reply:
            self.repo.add_message(
                case_id=case_id,
                sender_id="agent",
                sender_role="agent_service",
                content=final_decision.reply,
                thread_type="requester",
            )

        return self.repo.get_case_bundle(case_id)  # type: ignore[return-value]

    def _transition_state(
        self, case_id: str, target_state: str, waiting_on_role: str | None, trace_id: str
    ) -> None:
        """Validate workflow transition against workflows.yaml before persisting."""
        case = self.repo.get_case(case_id)
        if not case or case["status"] == target_state:
            return
        if not self.config.validate_transition(case["status"], target_state):
            # Log invalid transition attempt instead of silently corrupting state
            self.repo.log_audit(
                trace_id=trace_id,
                case_id=case_id,
                actor_id="agent",
                actor_role="agent_service",
                event_type="invalid_state_transition_blocked",
                payload={"from": case["status"], "to": target_state},
            )
            return
        self.repo.update_case_fields(case_id, status=target_state, waiting_on_role=waiting_on_role)
        self.repo.log_audit(
            trace_id=trace_id,
            case_id=case_id,
            actor_id="agent",
            actor_role="agent_service",
            event_type="state_transition",
            payload={"from": case["status"], "to": target_state, "waiting_on_role": waiting_on_role},
        )

    # ------------------------------------------------------------------
    # HITL Actions (Conflict Resolution, PRD Approval, PR Review, Feedback)
    # ------------------------------------------------------------------
    def submit_approval(
        self,
        case_id: str,
        approval_id: str,
        approver_id: str,
        approver_role: str,
        approved: bool,
        notes: str = "",
    ) -> dict[str, Any]:
        """Process HITL PRD/policy approval and create engineering tickets upon sign-off."""
        trace_id = short_id("TRC")
        self.guard.require_permission(approver_id, approver_role, "approve_prd", trace_id=trace_id, case_id=case_id)

        bundle = self.repo.get_case_bundle(case_id)
        if not bundle:
            raise ValueError(f"Case {case_id} not found")
        if any(c["status"] == "OPEN" for c in bundle["conflicts"]):
            raise ValueError("Cannot approve PRD while open stakeholder conflicts remain unresolved.")

        status = "APPROVED" if approved else "REJECTED"
        self.repo.resolve_approval(
            approval_id, status, approver_id, notes, approver_role=approver_role
        )
        if approved and bundle["latest_prd"]:
            prd = bundle["latest_prd"]
            self.repo.create_ticket(
                case_id=case_id,
                ticket_type="engineering_feature",
                title=f"Implement PRD v{prd['version']}: {bundle['case']['title']}",
                description=prd["sections"].get("problem_statement", bundle["case"]["description"]),
                priority="P2",
                acceptance_criteria=prd["sections"].get("acceptance_criteria", []),
                investigation_dossier={"prd_version": prd["version"], "approved_by": approver_id},
            )
            self._transition_state(case_id, "IN_EXECUTION", "engineer", trace_id)
            self.repo.add_message(
                case_id,
                "agent",
                "agent_service",
                f"PRD v{prd['version']} approved by `{approver_id}`. Actionable engineering ticket created and moved to `IN_EXECUTION`.",
            )
        else:
            self._transition_state(case_id, "SPECIFYING", "pm", trace_id)
            self.repo.add_message(
                case_id,
                "agent",
                "agent_service",
                f"Approval rejected by `{approver_id}` ({notes}). Returned to `SPECIFYING`.",
            )
        return self.repo.get_case_bundle(case_id)  # type: ignore[return-value]

    def resolve_conflict(
        self,
        case_id: str,
        conflict_id: str,
        resolver_id: str,
        resolver_role: str,
        resolution_notes: str,
        adopt_incoming: bool,
    ) -> dict[str, Any]:
        """Resolve an open requirement conflict with RBAC check and evolve PRD."""
        trace_id = short_id("TRC")
        self.guard.require_permission(resolver_id, resolver_role, "resolve_conflict", trace_id=trace_id, case_id=case_id)
        resolved = self.repo.resolve_conflict(
            conflict_id=conflict_id,
            resolution_notes=resolution_notes,
            resolved_by=resolver_id,
            resolved_role=resolver_role,
            adopt_incoming=adopt_incoming,
        )
        if not resolved:
            raise ValueError(f"Conflict {conflict_id} not found")
        self.repo.log_audit(
            trace_id=trace_id,
            case_id=case_id,
            actor_id=resolver_id,
            actor_role=resolver_role,
            event_type="conflict_resolved",
            payload={"conflict_id": conflict_id, "adopt_incoming": adopt_incoming, "notes": resolution_notes},
        )
        # Transition back to SPECIFYING/AWAITING_APPROVAL once all conflicts are closed
        remaining = [c for c in self.repo.get_conflicts(case_id) if c["status"] == "OPEN"]
        if not remaining:
            self._transition_state(case_id, "AWAITING_APPROVAL", "pm", trace_id)
            self.repo.add_message(
                case_id,
                "agent",
                "agent_service",
                f"Conflict `{conflict_id}` resolved by `{resolver_id}` ({'adopted incoming' if adopt_incoming else 'kept locked decision'}). PRD unblocked.",
            )
        return self.repo.get_case_bundle(case_id)  # type: ignore[return-value]

    def submit_feedback(
        self,
        case_id: str,
        ai_action: str,
        human_correction: str,
        reason: str,
        submitted_by: str,
        submitted_role: str,
    ) -> dict[str, Any]:
        """Capture wrong AI decision + correction and feed it into continuous learning memory."""
        trace_id = short_id("TRC")
        self.guard.require_permission(submitted_by, submitted_role, "submit_feedback", trace_id=trace_id, case_id=case_id)
        fb = self.repo.add_feedback(case_id, ai_action, human_correction, reason, submitted_by, submitted_role)
        lesson_id = self.kb.add_feedback_lesson(case_id, ai_action, human_correction, reason)
        self.repo.log_audit(
            trace_id=trace_id,
            case_id=case_id,
            actor_id=submitted_by,
            actor_role=submitted_role,
            event_type="ai_feedback_recorded",
            payload={"feedback_id": fb["id"], "lesson_kb_id": lesson_id},
        )
        return {"feedback": fb, "lesson_kb_id": lesson_id}
