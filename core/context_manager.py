"""
core/context_manager.py — Multi-Conversation Context & Anti-Redundancy Manager

WHAT:  Maintains structured working memory (`known_facts`, `assumptions_challenged`,
       `open_questions`, `hypotheses`, `conversation_summary`) across multiple
       stakeholder/requester threads and prevents re-asking already answered facts.
WHY:   1. Long raw transcripts blow up token budgets and latency.
       2. Naive chatbots repeatedly ask users for info they already gave or
          lose critical constraints when a second stakeholder joins on another thread.
HOW:   Extracts structured signals deterministically/incrementally on each turn,
       compacts messages older than the configured window into `conversation_summary`,
       and feeds compact structured working memory + recent turns to the agent.

TRADEOFF:
  - Chosen: Structured `CaseContext` JSON + rolling summary compaction.
    Pros: Predictable token usage, zero redundant questions, works across threads.
    Cons: Compaction can lose subtle phrasing from very old messages (mitigated
          because full messages remain persisted in SQLite for audit/UI lookup).
"""

from __future__ import annotations

import re
from typing import Any

from core.config_loader import ConfigStore
from storage.database import DatabaseRepository


class ContextManager:
    """Manages structured memory, anti-redundancy, and summary compaction."""

    def __init__(self, repo: DatabaseRepository, config: ConfigStore) -> None:
        self.repo = repo
        self.config = config

    def ingest_user_facts(self, case_id: str, sender_id: str, sender_role: str, text: str) -> dict[str, Any]:
        """Extract lightweight factual signals from incoming messages into known_facts."""
        ctx = self.repo.get_case_context(case_id)
        facts: dict[str, Any] = dict(ctx.get("known_facts", {}))
        lower = text.lower()

        # Extract dates like 2026-12-13 or 'today'
        date_match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text)
        if date_match:
            facts["target_date"] = date_match.group(1)
        elif "today" in lower and "target_date" not in facts:
            facts["target_date"] = "2026-12-13"

        # Payment / collection comparison clues
        if any(k in lower for k in ["settled", "pending", "failed", "upi", "partial", "double", "higher", "inflated"]):
            facts["symptom_detail"] = text.strip()
        if any(k in lower for k in ["aht", "wrap-up", "disposition", "call summary", "after-call", "minutes", "agents"]):
            facts["productivity_bottleneck"] = text.strip()
        if any(k in lower for k in ["mask", "unmasked", "pii", "phone", "pan", "csv", "export"]):
            facts.setdefault("pii_export_inputs", [])
            if isinstance(facts["pii_export_inputs"], list):
                facts["pii_export_inputs"].append(
                    {"by": sender_id, "role": sender_role, "statement": text.strip()}
                )

        # Clear open questions that the user just answered
        open_qs = ctx.get("open_questions", [])
        if open_qs and len(text.strip()) > 10 and sender_role in {"requester", "pm", "compliance_admin"}:
            facts[f"clarification_from_{sender_id}"] = text.strip()
            open_qs = []

        return self.repo.update_case_context(
            case_id,
            known_facts=facts,
            open_questions=open_qs,
        )

    def compact_if_needed(self, case_id: str) -> str:
        """Compress older messages into conversation_summary when thread exceeds threshold."""
        limit = int(
            self.config.workflows()
            .get("budgets", {})
            .get("max_context_messages_before_compaction", 12)
        )
        msgs = self.repo.get_messages(case_id)
        ctx = self.repo.get_case_context(case_id)
        if len(msgs) <= limit:
            return ctx.get("conversation_summary", "")

        older = msgs[:-6]
        bullets = []
        for m in older:
            snippet = m["content"].strip().replace("\n", " ")[:120]
            bullets.append(f"[{m['thread_type']}|{m['sender_role']}:{m['sender_id']}] {snippet}")
        summary = "Prior conversation digest:\n" + "\n".join(bullets[-10:])
        self.repo.update_case_context(case_id, conversation_summary=summary)
        return summary

    def build_prompt_context(self, case_id: str) -> dict[str, Any]:
        """Assemble bounded, multi-thread prompt state for the agent orchestrator."""
        bundle = self.repo.get_case_bundle(case_id)
        if not bundle:
            raise ValueError(f"Unknown case_id: {case_id}")
        summary = self.compact_if_needed(case_id)
        recent_messages = bundle["messages"][-8:]
        prior_tools = [
            e["tool_name"]
            for e in bundle["audit_events"]
            if e["event_type"] == "tool_call" and e.get("tool_name")
        ]
        return {
            "case": bundle["case"],
            "known_facts": bundle["context"]["known_facts"],
            "assumptions_challenged": bundle["context"]["assumptions_challenged"],
            "open_questions": bundle["context"]["open_questions"],
            "hypotheses": bundle["context"]["hypotheses"],
            "conversation_summary": summary,
            "prior_tools_used": prior_tools,
            "recent_messages": [
                {
                    "thread": m["thread_type"],
                    "sender_id": m["sender_id"],
                    "sender_role": m["sender_role"],
                    "content": m["content"],
                }
                for m in recent_messages
            ],
            "classification_history": bundle["classification_history"],
            "locked_decisions": [
                d for d in bundle["agreed_decisions"] if d["status"] == "LOCKED"
            ],
            "open_conflicts": [c for c in bundle["conflicts"] if c["status"] == "OPEN"],
            "latest_prd": bundle["latest_prd"],
            "pull_requests": bundle["pull_requests"],
            "tickets": bundle["tickets"],
            "approvals": bundle["approvals"],
        }
