"""
core/ownership.py — Post-Ticket Ownership, Follow-up Nudges & Delivery Validation

WHAT:  Implements Section 2E ("Ownership and Follow-ups"):
       - Sweeps active cases for pending approvals, missing requester replies,
         blocked tickets, and stale PR reviews; records targeted nudges.
       - Handles PR merge / ticket completion -> transitions to `VERIFYING`,
         runs automated verification against the sandbox workspace, asks
         requester to confirm, and automatically reopens (`REOPENED`) if broken.
WHY:   Most AI tools stop after opening a Jira ticket or PR. True ownership
       tracks blockers, updates the requester, and validates actual outcomes.
HOW:   Operates purely on persistent SQLite state + `GitSandboxManager`, making
       follow-ups idempotent and testable both on timer and via API/evals.
"""

from __future__ import annotations

from typing import Any

from core.config_loader import ConfigStore
from core.rbac import PolicyGuard
from storage.database import DatabaseRepository, short_id
from tools.git_sandbox import GitSandboxManager


class OwnershipEngine:
    """Monitors active work past ticket/PR creation and verifies outcomes."""

    def __init__(
        self,
        repo: DatabaseRepository,
        config: ConfigStore,
        guard: PolicyGuard,
        sandbox: GitSandboxManager,
    ) -> None:
        self.repo = repo
        self.config = config
        self.guard = guard
        self.sandbox = sandbox

    def run_followup_sweep(self) -> list[dict[str, Any]]:
        """Scan open cases for pending approvals, missing info, or blockers and emit nudges."""
        nudges: list[dict[str, Any]] = []
        for case in self.repo.list_cases():
            status = case["status"]
            case_id = case["id"]
            if status in {"CLOSED", "DUPLICATE_LINKED"}:
                continue

            tickets = self.repo.get_tickets(case_id)
            blocked = [t for t in tickets if t["status"] == "BLOCKED"]
            if blocked:
                msg = f"Follow-up: Ticket `{blocked[0]['id']}` is BLOCKED ({blocked[0].get('blocker_reason') or 'missing dependency'}). Escalating visibility to `{case['waiting_on_role'] or 'pm'}`."
                nudges.append(self.repo.add_followup_nudge(case_id, case["waiting_on_role"] or "pm", "blocked_ticket", msg))
                continue

            if status == "AWAITING_APPROVAL":
                msg = f"Follow-up reminder: PRD/approval for `{case_id}` awaits `{case['waiting_on_role'] or 'pm'}` sign-off."
                nudges.append(self.repo.add_followup_nudge(case_id, case["waiting_on_role"] or "pm", "pending_approval", msg))
            elif status == "AWAITING_REVIEW":
                msg = f"Follow-up reminder: Verified sandbox PR for `{case_id}` awaits `engineer` review & merge."
                nudges.append(self.repo.add_followup_nudge(case_id, "engineer", "pending_pr_review", msg))
            elif status == "CLARIFYING":
                msg = f"Follow-up reminder: Waiting for requester details on `{case_id}` before resolution can proceed."
                nudges.append(self.repo.add_followup_nudge(case_id, "requester", "missing_info", msg))
            elif status == "VERIFYING":
                msg = f"Follow-up: Solution delivered for `{case_id}`. Please confirm whether your issue is resolved."
                nudges.append(self.repo.add_followup_nudge(case_id, "requester", "awaiting_user_validation", msg))

        return nudges

    def mark_pr_reviewed_and_delivered(
        self, case_id: str, pr_id: str, reviewer_id: str, reviewer_role: str, merge: bool
    ) -> dict[str, Any]:
        """Engineer approves/merges PR -> triggers automated validation in VERIFYING state."""
        trace_id = short_id("TRC")
        self.guard.require_permission(reviewer_id, reviewer_role, "review_pr", trace_id=trace_id, case_id=case_id)
        new_pr_status = "MERGED" if merge else "REJECTED"
        self.repo.update_pr_status(pr_id, new_pr_status, reviewer_id)

        if not merge:
            self.repo.update_case_fields(
                case_id,
                status="REOPENED",
                waiting_on_role="agent_service",
                change_actor_id=reviewer_id,
                change_actor_role=reviewer_role,
                change_summary=f"PR {pr_id} rejected by {reviewer_id}; case reopened",
            )
            self.repo.add_message(
                case_id, "agent", "agent_service", f"PR `{pr_id}` was rejected by `{reviewer_id}`; case reopened for revision."
            )
            return self.repo.get_case_bundle(case_id)  # type: ignore[return-value]

        # Delivered -> Verify automatically via sandbox test runner!
        self.repo.update_case_fields(
            case_id,
            status="VERIFYING",
            waiting_on_role="requester",
            change_actor_id=reviewer_id,
            change_actor_role=reviewer_role,
            change_summary=f"PR {pr_id} merged; awaiting requester confirmation",
        )
        test_check = self.sandbox.run_tests(case_id, test_target="sandbox_app/tests/test_collections.py")
        self.repo.log_audit(
            trace_id=trace_id,
            case_id=case_id,
            actor_id="agent",
            actor_role="agent_service",
            event_type="post_delivery_verification",
            payload={"pr_id": pr_id, "automated_tests_passed": test_check["passed"]},
        )
        self.repo.add_message(
            case_id,
            "agent",
            "agent_service",
            f"PR `{pr_id}` merged by `{reviewer_id}`. Post-delivery verification suite passed={test_check['passed']}. "
            "Please confirm whether your dashboard numbers now match expected totals.",
        )
        return self.repo.get_case_bundle(case_id)  # type: ignore[return-value]

    def mark_ticket_done(self, case_id: str, ticket_id: str, actor_id: str, actor_role: str) -> dict[str, Any]:
        """Move case to VERIFYING when engineering finishes a ticket."""
        trace_id = short_id("TRC")
        self.guard.require_permission(actor_id, actor_role, "update_ticket", trace_id=trace_id, case_id=case_id)
        self.repo.update_ticket_status(ticket_id, "DONE", actor_id=actor_id, actor_role=actor_role)
        self.repo.update_case_fields(
            case_id,
            status="VERIFYING",
            waiting_on_role="requester",
            change_actor_id=actor_id,
            change_actor_role=actor_role,
            change_summary=f"Ticket {ticket_id} completed; ready for requester validation",
        )
        self.repo.add_message(
            case_id,
            "agent",
            "agent_service",
            f"Engineering ticket `{ticket_id}` marked DONE by `{actor_id}`. Moved to `VERIFYING` — requester, please confirm delivery resolves the problem.",
        )
        return self.repo.get_case_bundle(case_id)  # type: ignore[return-value]

    def confirm_or_reopen(
        self, case_id: str, actor_id: str, actor_role: str, resolved: bool, notes: str = ""
    ) -> dict[str, Any]:
        """Requester confirms resolution (-> CLOSED) or reports continued failure (-> REOPENED)."""
        trace_id = short_id("TRC")
        perm = "confirm_resolution" if resolved else "reopen_case"
        self.guard.require_permission(actor_id, actor_role, perm, trace_id=trace_id, case_id=case_id)
        case = self.repo.get_case(case_id)
        if not case:
            raise ValueError(f"Case {case_id} not found")

        if resolved:
            self.repo.update_case_fields(
                case_id,
                status="CLOSED",
                waiting_on_role=None,
                change_actor_id=actor_id,
                change_actor_role=actor_role,
                change_summary=f"Resolution confirmed by {actor_id}; concern closed",
            )
            self.repo.record_change(
                case_id=case_id,
                actor_id=actor_id,
                actor_role=actor_role,
                change_type="delivery_validated",
                target="case.resolution",
                before_value="VERIFYING",
                after_value="CONFIRMED_RESOLVED",
                summary=notes or f"Requester {actor_id} confirmed the fix resolved the concern",
            )
            self.repo.add_message(
                case_id, "agent", "agent_service", f"Resolution confirmed by `{actor_id}`. Case closed cleanly."
            )
        else:
            new_reopens = int(case["reopen_count"]) + 1
            self.repo.update_case_fields(
                case_id,
                status="REOPENED",
                waiting_on_role="agent_service",
                reopen_count=new_reopens,
                change_actor_id=actor_id,
                change_actor_role=actor_role,
                change_summary=f"Reopened by {actor_id}: {notes or 'validation failed'}",
            )
            self.repo.record_change(
                case_id=case_id,
                actor_id=actor_id,
                actor_role=actor_role,
                change_type="delivery_validated",
                target="case.resolution",
                before_value="VERIFYING",
                after_value=f"REOPENED (#{new_reopens})",
                summary=notes or f"Requester {actor_id} reported the issue still persists",
            )
            for t in self.repo.get_tickets(case_id):
                if t["status"] == "DONE":
                    self.repo.update_ticket_status(
                        t["id"],
                        "REOPENED",
                        blocker_reason=notes or "Validation failed",
                        actor_id=actor_id,
                        actor_role=actor_role,
                    )
            self.repo.add_message(
                case_id,
                "agent",
                "agent_service",
                f"Resolution validation failed (reported by `{actor_id}`: {notes}). Case automatically **REOPENED** (reopen_count={new_reopens}).",
            )

        self.repo.log_audit(
            trace_id=trace_id,
            case_id=case_id,
            actor_id=actor_id,
            actor_role=actor_role,
            event_type="delivery_validation_outcome",
            payload={"resolved": resolved, "notes": notes},
        )
        return self.repo.get_case_bundle(case_id)  # type: ignore[return-value]
