"""
knowledge/seed_knowledge.py — Initial Tiered Knowledge Base Seeder

WHAT:  Populates business rules (from YAML), product documentation, resolved
       historical bugs, active/superseded historical PRDs, and an AI feedback
       lesson into `knowledge_items` + FTS5 index.
WHY:   Enables immediate demonstration of Section 2F ("Knowledge and Continuous
       Learning"): authority weighting, duplicate/recurring pattern matching,
       and filtering outdated/conflicting historical specs.
"""

from __future__ import annotations

from core.config_loader import ConfigStore
from storage.knowledge import KnowledgeService


def seed_knowledge_base(kb: KnowledgeService, config: ConfigStore) -> None:
    """Idempotently seed all baseline knowledge items."""
    # Tier 1: Authoritative Business & Compliance Rules
    for rule in config.business_rules():
        kb.upsert_item(
            item_id=rule["id"],
            kind="business_rule",
            authority_tier=int(rule.get("authority_tier", 1)),
            title=rule["title"],
            domain=rule["domain"],
            content=f"{rule['summary']} Enforcement: {rule['enforcement']}",
            status=rule.get("status", "active"),
            effective_date=rule.get("effective_date", "2026-01-01"),
            source_ref="config/business_rules.yaml",
        )

    # Tier 2: Existing Product Documentation
    docs = [
        (
            "DOC-REPORTS-001",
            "Existing Report Download & PII Masking Capability",
            "reports",
            "Operations and Finance already have a daily CSV collection report download endpoint (`sandbox_app/reports_service.py:export_daily_report`). Customer phone and PAN fields are masked by default unless exported by finance_manager/compliance_admin with audit logging.",
            "active",
            None,
            "2026-02-20",
        ),
        (
            "DOC-DIALER-001",
            "Outbound Dialer Architecture & Calling Window Config",
            "dialer",
            "Dialer checks `sandbox_app/config/dialer_config.json` (`start_hour_local=8`, `end_hour_local=19`) via `dialer_service.can_place_call`. Calls after 7 PM local time are blocked intentionally per RULE-COMP-001.",
            "active",
            None,
            "2026-01-15",
        ),
        (
            "DOC-COLL-001",
            "Collection Dashboard Architecture",
            "collections",
            "Operations Collection Dashboard reads `collections_service.get_daily_collection_total` while Finance Ledger reconciliation uses `get_settled_ledger_total` (`status = 'SETTLED'`). Both must agree per RULE-FIN-003.",
            "active",
            None,
            "2026-02-01",
        ),
    ]
    for item_id, title, domain, content, status, sup, eff in docs:
        kb.upsert_item(
            item_id=item_id,
            kind="product_doc",
            authority_tier=2,
            title=title,
            domain=domain,
            content=content,
            status=status,
            superseded_by=sup,
            effective_date=eff,
            source_ref="product_docs",
        )

    # Tier 3: Previously Resolved Bug
    kb.upsert_item(
        item_id="BUG-HIST-042",
        kind="resolved_bug",
        authority_tier=3,
        title="Resolved: WhatsApp reminder dispatch failed with ERR_WA_TEMPLATE_404",
        domain="whatsapp",
        content="Root cause was worker referencing unapproved template version `payment_reminder_v3` while `whatsapp_config.json` approved `payment_reminder_v2`. Resolved by updating template name to match approved config.",
        status="active",
        effective_date="2026-11-10",
        source_ref="postmortem/BUG-HIST-042",
    )

    # Tier 4: Outdated / Superseded Historical PRD (proves stale/conflicting doc handling!)
    kb.upsert_item(
        item_id="PRD-2025-OLD-EXPORT",
        kind="historical_prd",
        authority_tier=4,
        title="[OUTDATED 2025] Unmasked Bulk Phone CSV Export for All Ops Agents",
        domain="reports",
        content="Deprecated 2025 draft allowing all operations agents to export raw unmasked customer phone numbers to CSV without masking.",
        status="superseded",
        superseded_by="RULE-COMP-002",
        effective_date="2025-05-01",
        source_ref="archive/PRD-2025-OLD-EXPORT",
    )

    # Tier 2: Episodic AI Feedback Lesson
    kb.upsert_item(
        item_id="KB-FB-INIT-001",
        kind="ai_feedback_lesson",
        authority_tier=2,
        title="Always verify compliance rules before classifying user 'Please fix' requests as bugs",
        domain="dialer",
        content="Previous mistake: AI treated a calling-hours block as a software bug. Human correction: Always check business_rules.yaml and dialer_config.json first to distinguish bugs from intentional compliance restrictions.",
        status="active",
        effective_date="2026-11-28",
        source_ref="eval_feedback/001",
    )
