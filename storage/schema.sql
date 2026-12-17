-- ==============================================================================
-- storage/schema.sql — Persistent State, Multi-Thread Context, PRD Ledger & Audit
-- ==============================================================================
-- WHAT:  Relational + FTS5 schema storing cases, multi-party threads, context
--        state, classification history, versioned PRDs, immutable locked
--        decisions, stakeholder conflicts, PRs, tickets, tiered knowledge,
--        human feedback, and append-only audit traces.
-- WHY:   1. Persistent memory & workflow state across conversations and restarts.
--        2. Prevents silent overwriting of agreed requirements via an explicit
--           `agreed_decisions` ledger + `conflicts` table.
--        3. Supports full observability (every tool call, latency, token cost).
-- TRADEOFF:
--   - Chosen: SQLite (WAL mode + JSON1 + FTS5) in a single local database file.
--     Pros: Zero ops/daemon dependency, ACID transactions, deterministic evals.
--     Cons: Single-writer concurrency ceiling compared to PostgreSQL; mitigated
--           via WAL mode + short transactions and clean Repository abstraction.
-- ==============================================================================

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    requester_id TEXT NOT NULL,
    status TEXT NOT NULL,
    classification TEXT,
    classification_confidence REAL DEFAULT 0.0,
    owner_role TEXT NOT NULL DEFAULT 'agent_service',
    waiting_on_role TEXT,
    duplicate_of_case_id TEXT,
    reopen_count INTEGER NOT NULL DEFAULT 0,
    fix_attempts INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    total_cost_usd REAL NOT NULL DEFAULT 0.0,
    total_latency_ms INTEGER NOT NULL DEFAULT 0,
    sla_due_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Structured working memory per case: avoids losing facts or re-asking questions.
CREATE TABLE IF NOT EXISTS case_context (
    case_id TEXT PRIMARY KEY REFERENCES cases(id) ON DELETE CASCADE,
    known_facts_json TEXT NOT NULL DEFAULT '{}',
    assumptions_challenged_json TEXT NOT NULL DEFAULT '[]',
    open_questions_json TEXT NOT NULL DEFAULT '[]',
    hypotheses_json TEXT NOT NULL DEFAULT '[]',
    conversation_summary TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

-- Multi-conversation support: separate requester, stakeholder, and engineering threads.
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    thread_type TEXT NOT NULL, -- requester | stakeholder | engineering | followup
    participant_id TEXT NOT NULL,
    participant_role TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    sender_id TEXT NOT NULL,
    sender_role TEXT NOT NULL,
    content TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

-- Append-only classification history enables transparent reclassification with evidence.
CREATE TABLE IF NOT EXISTS classification_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    previous_label TEXT,
    new_label TEXT NOT NULL,
    confidence REAL NOT NULL,
    rationale TEXT NOT NULL,
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    triggered_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- Versioned PRDs so requirement evolution never erases prior versions.
CREATE TABLE IF NOT EXISTS prd_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    sections_json TEXT NOT NULL,
    author_id TEXT NOT NULL,
    approval_status TEXT NOT NULL DEFAULT 'draft', -- draft | pending_approval | approved | blocked_on_conflict
    approved_by TEXT,
    created_at TEXT NOT NULL
);

-- Immutable/locked decision ledger: protects agreed decisions from silent overwrites.
CREATE TABLE IF NOT EXISTS agreed_decisions (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    topic TEXT NOT NULL,
    statement TEXT NOT NULL,
    agreed_by TEXT NOT NULL,
    agreed_role TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'LOCKED', -- LOCKED | SUPERSEDED
    superseded_by_decision_id TEXT,
    created_at TEXT NOT NULL
);

-- Explicit stakeholder or business-rule conflict records.
CREATE TABLE IF NOT EXISTS conflicts (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    existing_decision_id TEXT REFERENCES agreed_decisions(id),
    existing_position TEXT NOT NULL,
    existing_owner TEXT NOT NULL,
    incoming_claim TEXT NOT NULL,
    incoming_owner TEXT NOT NULL,
    incoming_role TEXT NOT NULL,
    impact_summary TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN', -- OPEN | RESOLVED
    resolution_notes TEXT,
    resolved_by TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS pull_requests (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    branch_name TEXT NOT NULL,
    title TEXT NOT NULL,
    root_cause TEXT NOT NULL,
    diff_text TEXT NOT NULL,
    test_summary TEXT NOT NULL,
    tests_passed INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'AWAITING_REVIEW', -- AWAITING_REVIEW | MERGED | REJECTED | ROLLED_BACK
    reviewer_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tickets (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    ticket_type TEXT NOT NULL, -- engineering_bug | engineering_feature | config_change
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    priority TEXT NOT NULL DEFAULT 'P2',
    acceptance_criteria_json TEXT NOT NULL DEFAULT '[]',
    investigation_dossier_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'OPEN', -- OPEN | IN_PROGRESS | BLOCKED | DONE | REOPENED
    blocker_reason TEXT,
    assignee_role TEXT NOT NULL DEFAULT 'engineer',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    artifact_type TEXT NOT NULL, -- prd | config_exception | pr_merge
    target_role TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING', -- PENDING | APPROVED | REJECTED
    approver_id TEXT,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Tiered knowledge base with authority hierarchy and deprecation metadata.
CREATE TABLE IF NOT EXISTS knowledge_items (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL, -- business_rule | product_doc | resolved_bug | historical_prd | ai_feedback_lesson
    authority_tier INTEGER NOT NULL, -- 1=highest (rules/code) .. 4=historical/unverified
    title TEXT NOT NULL,
    domain TEXT NOT NULL,
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active', -- active | deprecated | superseded
    superseded_by TEXT,
    source_ref TEXT,
    effective_date TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
    item_id UNINDEXED,
    title,
    domain,
    content
);

-- Continuous learning: captures wrong AI actions + human corrections.
CREATE TABLE IF NOT EXISTS ai_feedback (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    ai_action TEXT NOT NULL,
    human_correction TEXT NOT NULL,
    reason TEXT NOT NULL,
    submitted_by TEXT NOT NULL,
    submitted_role TEXT NOT NULL,
    exported_to_eval INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

-- Append-only observability & audit trail for every LLM, tool, RBAC, and state action.
CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id TEXT NOT NULL,
    case_id TEXT,
    actor_id TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    event_type TEXT NOT NULL,
    tool_name TEXT,
    model_tier TEXT,
    latency_ms INTEGER DEFAULT 0,
    tokens_used INTEGER DEFAULT 0,
    cost_usd REAL DEFAULT 0.0,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS followup_nudges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    target_role TEXT NOT NULL,
    reason TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- Unified user-facing change history: tracks every mutation performed on a concern.
CREATE TABLE IF NOT EXISTS case_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    actor_id TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    change_type TEXT NOT NULL,
    target TEXT NOT NULL,
    before_value TEXT,
    after_value TEXT,
    summary TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
