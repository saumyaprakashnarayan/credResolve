"""
storage/database.py — Persistent Workflow State & Audit Repository

WHAT:  Provides thread-safe SQLite connection helpers, schema initialization,
       and clean CRUD/event-logging methods for cases, context, conversations,
       PRDs, locked decisions, conflicts, PRs, tickets, approvals, and audits.
WHY:   Keeps agent reasoning stateless-in-memory and durable-on-disk so multi-turn
       conversations, long-running approvals, live server restarts, and post-
       delivery reopens work reliably without losing history.
WHO:   Used by the Agent Orchestrator, Tools, Ownership Engine, and Flask API.
WHEN:  Initialized on app startup (`init_db`) and invoked on every turn/event.
WHERE: Persists to `APP_DB_PATH` (default `data/platform.db`) and opens
       `SANDBOX_DB_PATH` strictly via SQLite URI `?mode=ro` for read-only safety.
HOW:   Uses short-lived ACID SQLite connections with WAL mode + JSON columns,
       plus append-only tables (`audit_events`, `classification_history`,
       `prd_versions`, `agreed_decisions`) so no history is silently destroyed.

TRADEOFF:
  - Chosen: Lightweight raw `sqlite3` Repository class over SQLAlchemy ORM.
    Pros: Zero ORM abstraction leaks, direct FTS5 virtual-table control,
          deterministic SQLite `?mode=ro` read-only enforcement.
    Cons: Manual SQL queries require careful schema alignment (covered by tests).
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

BASE_DIR = Path(__file__).resolve().parent.parent
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def future_iso(hours: int) -> str:
    """Return UTC ISO-8601 timestamp `hours` in the future for SLA tracking."""
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def short_id(prefix: str) -> str:
    """Generate a readable, collision-resistant prefixed identifier."""
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


class DatabaseRepository:
    """Repository encapsulating all persistent state for the platform."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        default_path = os.getenv("APP_DB_PATH", str(BASE_DIR / "data" / "platform.db"))
        self.db_path = Path(db_path or default_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Yield a transactional SQLite connection with row dictionary access."""
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        """Apply idempotent schema DDL from schema.sql."""
        schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
        with self.connect() as conn:
            conn.executescript(schema_sql)

    @staticmethod
    def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    # ------------------------------------------------------------------
    # Case & Context Management
    # ------------------------------------------------------------------
    def create_case(
        self,
        title: str,
        description: str,
        requester_id: str,
        sla_hours: int = 24,
    ) -> dict[str, Any]:
        """Create a new case along with initial context and requester thread."""
        now = utc_now_iso()
        case_id = short_id("CASE")
        conv_id = short_id("CONV")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO cases (
                    id, title, description, requester_id, status,
                    owner_role, sla_due_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'INTAKE', 'agent_service', ?, ?, ?)
                """,
                (case_id, title, description, requester_id, future_iso(sla_hours), now, now),
            )
            conn.execute(
                """
                INSERT INTO case_context (
                    case_id, known_facts_json, assumptions_challenged_json,
                    open_questions_json, hypotheses_json, conversation_summary, updated_at
                ) VALUES (?, '{}', '[]', '[]', '[]', '', ?)
                """,
                (case_id, now),
            )
            conn.execute(
                """
                INSERT INTO conversations (
                    id, case_id, thread_type, participant_id, participant_role, created_at
                ) VALUES (?, ?, 'requester', ?, 'requester', ?)
                """,
                (conv_id, case_id, requester_id, now),
            )
            conn.execute(
                """
                INSERT INTO messages (
                    conversation_id, case_id, sender_id, sender_role, content, metadata_json, created_at
                ) VALUES (?, ?, ?, 'requester', ?, '{}', ?)
                """,
                (conv_id, case_id, requester_id, description, now),
            )
            self._insert_change(
                conn,
                case_id=case_id,
                actor_id=requester_id,
                actor_role="requester",
                change_type="status_change",
                target="case.status",
                before_value=None,
                after_value="INTAKE",
                summary=f"Concern raised: {title}",
                created_at=now,
            )
        return self.get_case(case_id)  # type: ignore[return-value]

    def get_case(self, case_id: str) -> dict[str, Any] | None:
        """Fetch a case row by ID."""
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
            return self._row_to_dict(row)

    def list_cases(self) -> list[dict[str, Any]]:
        """List all cases ordered newest-first."""
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM cases ORDER BY updated_at DESC").fetchall()
            return [dict(r) for r in rows]

    def update_case_fields(
        self,
        case_id: str,
        change_actor_id: str = "agent",
        change_actor_role: str = "agent_service",
        change_summary: str | None = None,
        **fields: Any,
    ) -> None:
        """Update specific columns on a case while always bumping updated_at and logging status changes."""
        if not fields:
            return
        prev = self.get_case(case_id)
        now = utc_now_iso()
        fields["updated_at"] = now
        cols = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [case_id]
        with self.connect() as conn:
            conn.execute(f"UPDATE cases SET {cols} WHERE id = ?", vals)
            if "status" in fields and prev and prev.get("status") != fields["status"]:
                self._insert_change(
                    conn,
                    case_id=case_id,
                    actor_id=change_actor_id,
                    actor_role=change_actor_role,
                    change_type="status_change",
                    target="case.status",
                    before_value=prev.get("status"),
                    after_value=str(fields["status"]),
                    summary=change_summary
                    or f"Status changed from {prev.get('status')} to {fields['status']}",
                    created_at=now,
                )

    def add_case_usage(self, case_id: str, tokens: int, cost_usd: float, latency_ms: int) -> None:
        """Accumulate LLM token/cost/latency metrics for cost-awareness reporting."""
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE cases
                SET total_tokens = total_tokens + ?,
                    total_cost_usd = total_cost_usd + ?,
                    total_latency_ms = total_latency_ms + ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (tokens, cost_usd, latency_ms, utc_now_iso(), case_id),
            )

    def get_case_context(self, case_id: str) -> dict[str, Any]:
        """Return structured CaseContext JSON decoded into Python primitives."""
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM case_context WHERE case_id = ?", (case_id,)).fetchone()
            if not row:
                return {
                    "case_id": case_id,
                    "known_facts": {},
                    "assumptions_challenged": [],
                    "open_questions": [],
                    "hypotheses": [],
                    "conversation_summary": "",
                }
            return {
                "case_id": row["case_id"],
                "known_facts": json.loads(row["known_facts_json"]),
                "assumptions_challenged": json.loads(row["assumptions_challenged_json"]),
                "open_questions": json.loads(row["open_questions_json"]),
                "hypotheses": json.loads(row["hypotheses_json"]),
                "conversation_summary": row["conversation_summary"],
                "updated_at": row["updated_at"],
            }

    def update_case_context(
        self,
        case_id: str,
        known_facts: dict[str, Any] | None = None,
        assumptions_challenged: list[Any] | None = None,
        open_questions: list[Any] | None = None,
        hypotheses: list[Any] | None = None,
        conversation_summary: str | None = None,
    ) -> dict[str, Any]:
        """Merge or update structured context fields without losing prior known facts."""
        current = self.get_case_context(case_id)
        if known_facts:
            merged_facts = dict(current["known_facts"])
            merged_facts.update(known_facts)
        else:
            merged_facts = current["known_facts"]

        new_assumptions = (
            assumptions_challenged
            if assumptions_challenged is not None
            else current["assumptions_challenged"]
        )
        new_questions = open_questions if open_questions is not None else current["open_questions"]
        new_hypotheses = hypotheses if hypotheses is not None else current["hypotheses"]
        new_summary = (
            conversation_summary
            if conversation_summary is not None
            else current["conversation_summary"]
        )

        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE case_context
                SET known_facts_json = ?,
                    assumptions_challenged_json = ?,
                    open_questions_json = ?,
                    hypotheses_json = ?,
                    conversation_summary = ?,
                    updated_at = ?
                WHERE case_id = ?
                """,
                (
                    json.dumps(merged_facts),
                    json.dumps(new_assumptions),
                    json.dumps(new_questions),
                    json.dumps(new_hypotheses),
                    new_summary,
                    now,
                    case_id,
                ),
            )
            added_or_updated = [
                k for k, v in merged_facts.items() if current["known_facts"].get(k) != v
            ]
            if added_or_updated:
                self._insert_change(
                    conn,
                    case_id=case_id,
                    actor_id="agent",
                    actor_role="agent_service",
                    change_type="context_updated",
                    target="case.known_facts",
                    before_value=json.dumps({k: current["known_facts"].get(k) for k in added_or_updated}),
                    after_value=json.dumps({k: merged_facts[k] for k in added_or_updated}),
                    summary=f"Captured context details: {', '.join(added_or_updated)}",
                    created_at=now,
                )
            if new_questions != current["open_questions"]:
                self._insert_change(
                    conn,
                    case_id=case_id,
                    actor_id="agent",
                    actor_role="agent_service",
                    change_type="context_updated",
                    target="case.open_questions",
                    before_value=f"{len(current['open_questions'])} open question(s)",
                    after_value=f"{len(new_questions)} open question(s)",
                    summary=(
                        "Cleared answered clarification questions"
                        if len(new_questions) < len(current["open_questions"])
                        else f"Updated open clarification questions ({len(new_questions)})"
                    ),
                    created_at=now,
                )
        return self.get_case_context(case_id)

    # ------------------------------------------------------------------
    # Multi-Thread Conversations
    # ------------------------------------------------------------------
    def get_or_create_conversation(
        self, case_id: str, thread_type: str, participant_id: str, participant_role: str
    ) -> str:
        """Isolate separate requester, stakeholder, and engineering conversations per case."""
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT id FROM conversations
                WHERE case_id = ? AND thread_type = ? AND participant_id = ?
                """,
                (case_id, thread_type, participant_id),
            ).fetchone()
            if row:
                return row["id"]
            conv_id = short_id("CONV")
            conn.execute(
                """
                INSERT INTO conversations (
                    id, case_id, thread_type, participant_id, participant_role, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (conv_id, case_id, thread_type, participant_id, participant_role, utc_now_iso()),
            )
            return conv_id

    def add_message(
        self,
        case_id: str,
        sender_id: str,
        sender_role: str,
        content: str,
        thread_type: str = "requester",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append a message to the appropriate conversation thread."""
        conv_id = self.get_or_create_conversation(case_id, thread_type, sender_id, sender_role)
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO messages (
                    conversation_id, case_id, sender_id, sender_role, content, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (conv_id, case_id, sender_id, sender_role, content, json.dumps(metadata or {}), now),
            )
            msg_id = cur.lastrowid
            conn.execute("UPDATE cases SET updated_at = ? WHERE id = ?", (now, case_id))
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
            return dict(row)  # type: ignore[arg-type]

    def get_messages(self, case_id: str, thread_type: str | None = None) -> list[dict[str, Any]]:
        """Retrieve ordered messages for a case (all threads or one specific thread)."""
        with self.connect() as conn:
            if thread_type:
                rows = conn.execute(
                    """
                    SELECT m.*, c.thread_type
                    FROM messages m
                    JOIN conversations c ON m.conversation_id = c.id
                    WHERE m.case_id = ? AND c.thread_type = ?
                    ORDER BY m.id ASC
                    """,
                    (case_id, thread_type),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT m.*, c.thread_type
                    FROM messages m
                    JOIN conversations c ON m.conversation_id = c.id
                    WHERE m.case_id = ?
                    ORDER BY m.id ASC
                    """,
                    (case_id,),
                ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Classification History (Append-Only)
    # ------------------------------------------------------------------
    def record_classification(
        self,
        case_id: str,
        new_label: str,
        confidence: float,
        rationale: str,
        evidence_refs: list[str],
        triggered_by: str,
    ) -> dict[str, Any]:
        """Record initial classification or reclassification with cited evidence."""
        case = self.get_case(case_id)
        prev_label = case["classification"] if case else None
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO classification_history (
                    case_id, previous_label, new_label, confidence, rationale,
                    evidence_refs_json, triggered_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    case_id,
                    prev_label,
                    new_label,
                    confidence,
                    rationale,
                    json.dumps(evidence_refs),
                    triggered_by,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE cases
                SET classification = ?, classification_confidence = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_label, confidence, now, case_id),
            )
            self._insert_change(
                conn,
                case_id=case_id,
                actor_id=triggered_by,
                actor_role="agent_service",
                change_type="classification_change",
                target="case.classification",
                before_value=prev_label or "unclassified",
                after_value=f"{new_label} ({round(confidence * 100)}%)",
                summary=rationale,
                metadata={"evidence_refs": evidence_refs},
                created_at=now,
            )
        return {
            "previous_label": prev_label,
            "new_label": new_label,
            "confidence": confidence,
            "rationale": rationale,
            "evidence_refs": evidence_refs,
        }

    def get_classification_history(self, case_id: str) -> list[dict[str, Any]]:
        """Return full classification and reclassification timeline."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM classification_history WHERE case_id = ? ORDER BY id ASC",
                (case_id,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["evidence_refs"] = json.loads(d.pop("evidence_refs_json"))
                out.append(d)
            return out

    # ------------------------------------------------------------------
    # PRDs, Locked Agreed Decisions & Conflicts
    # ------------------------------------------------------------------
    def save_prd_version(
        self,
        case_id: str,
        sections: dict[str, Any],
        author_id: str,
        approval_status: str = "draft",
    ) -> dict[str, Any]:
        """Insert an immutable PRD version so requirement evolution never erases history."""
        now = utc_now_iso()
        prev_prd = self.get_latest_prd(case_id)
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS max_v FROM prd_versions WHERE case_id = ?",
                (case_id,),
            ).fetchone()
            next_v = int(row["max_v"]) + 1
            conn.execute(
                """
                INSERT INTO prd_versions (
                    case_id, version, sections_json, author_id, approval_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (case_id, next_v, json.dumps(sections), author_id, approval_status, now),
            )
            prev_sections = prev_prd["sections"] if prev_prd else {}
            changed_keys = [k for k, v in sections.items() if prev_sections.get(k) != v]
            self._insert_change(
                conn,
                case_id=case_id,
                actor_id=author_id,
                actor_role="agent_service",
                change_type="prd_saved",
                target=f"PRD v{next_v}",
                before_value=f"v{prev_prd['version']}" if prev_prd else None,
                after_value=f"v{next_v} ({approval_status})",
                summary=(
                    f"Saved PRD v{next_v} ({len(changed_keys)} section(s): {', '.join(changed_keys[:6])})"
                ),
                metadata={"changed_sections": changed_keys},
                created_at=now,
            )
        return self.get_latest_prd(case_id)  # type: ignore[return-value]

    def get_latest_prd(self, case_id: str) -> dict[str, Any] | None:
        """Return the latest PRD version for a case."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM prd_versions WHERE case_id = ? ORDER BY version DESC LIMIT 1",
                (case_id,),
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            d["sections"] = json.loads(d.pop("sections_json"))
            return d

    def get_prd_versions(self, case_id: str) -> list[dict[str, Any]]:
        """List all PRD revisions for a case."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM prd_versions WHERE case_id = ? ORDER BY version ASC",
                (case_id,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["sections"] = json.loads(d.pop("sections_json"))
                out.append(d)
            return out

    def add_agreed_decision(
        self, case_id: str, topic: str, statement: str, agreed_by: str, agreed_role: str
    ) -> dict[str, Any]:
        """Lock an agreed decision so later contradictory inputs trigger conflict detection."""
        dec_id = short_id("DEC")
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO agreed_decisions (
                    id, case_id, topic, statement, agreed_by, agreed_role, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'LOCKED', ?)
                """,
                (dec_id, case_id, topic, statement, agreed_by, agreed_role, now),
            )
            self._insert_change(
                conn,
                case_id=case_id,
                actor_id=agreed_by,
                actor_role=agreed_role,
                change_type="decision_locked",
                target=topic,
                before_value=None,
                after_value=statement,
                summary=f"Locked agreed decision ({dec_id}) on '{topic}'",
                created_at=now,
            )
            row = conn.execute("SELECT * FROM agreed_decisions WHERE id = ?", (dec_id,)).fetchone()
            return dict(row)  # type: ignore[arg-type]

    def get_agreed_decisions(self, case_id: str, only_locked: bool = False) -> list[dict[str, Any]]:
        """Fetch agreed decisions for a case."""
        with self.connect() as conn:
            if only_locked:
                rows = conn.execute(
                    "SELECT * FROM agreed_decisions WHERE case_id = ? AND status = 'LOCKED' ORDER BY created_at ASC",
                    (case_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM agreed_decisions WHERE case_id = ? ORDER BY created_at ASC",
                    (case_id,),
                ).fetchall()
            return [dict(r) for r in rows]

    def record_conflict(
        self,
        case_id: str,
        existing_decision_id: str | None,
        existing_position: str,
        existing_owner: str,
        incoming_claim: str,
        incoming_owner: str,
        incoming_role: str,
        impact_summary: str,
    ) -> dict[str, Any]:
        """Persist an explicit requirement or business-rule conflict without overwriting state."""
        conflict_id = short_id("CONF")
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO conflicts (
                    id, case_id, existing_decision_id, existing_position, existing_owner,
                    incoming_claim, incoming_owner, incoming_role, impact_summary,
                    status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
                """,
                (
                    conflict_id,
                    case_id,
                    existing_decision_id,
                    existing_position,
                    existing_owner,
                    incoming_claim,
                    incoming_owner,
                    incoming_role,
                    impact_summary,
                    now,
                ),
            )
            self._insert_change(
                conn,
                case_id=case_id,
                actor_id=incoming_owner,
                actor_role=incoming_role,
                change_type="conflict_recorded",
                target=conflict_id,
                before_value=existing_position,
                after_value=incoming_claim,
                summary=f"Recorded requirement conflict ({conflict_id}): {impact_summary}",
                created_at=now,
            )
            row = conn.execute("SELECT * FROM conflicts WHERE id = ?", (conflict_id,)).fetchone()
            return dict(row)  # type: ignore[arg-type]

    def get_conflicts(self, case_id: str) -> list[dict[str, Any]]:
        """Fetch all conflicts recorded against a case."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM conflicts WHERE case_id = ? ORDER BY created_at ASC",
                (case_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def resolve_conflict(
        self,
        conflict_id: str,
        resolution_notes: str,
        resolved_by: str,
        resolved_role: str,
        adopt_incoming: bool,
    ) -> dict[str, Any] | None:
        """Resolve an open conflict and optionally supersede the prior locked decision."""
        now = utc_now_iso()
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM conflicts WHERE id = ?", (conflict_id,)).fetchone()
            if not row:
                return None
            conflict = dict(row)
            conn.execute(
                """
                UPDATE conflicts
                SET status = 'RESOLVED', resolution_notes = ?, resolved_by = ?, resolved_at = ?
                WHERE id = ?
                """,
                (resolution_notes, resolved_by, now, conflict_id),
            )
            if adopt_incoming and conflict["existing_decision_id"]:
                new_dec_id = short_id("DEC")
                old_dec = conn.execute(
                    "SELECT * FROM agreed_decisions WHERE id = ?",
                    (conflict["existing_decision_id"],),
                ).fetchone()
                topic = old_dec["topic"] if old_dec else "resolved_conflict"
                conn.execute(
                    """
                    INSERT INTO agreed_decisions (
                        id, case_id, topic, statement, agreed_by, agreed_role, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'LOCKED', ?)
                    """,
                    (
                        new_dec_id,
                        conflict["case_id"],
                        topic,
                        conflict["incoming_claim"],
                        resolved_by,
                        resolved_role,
                        now,
                    ),
                )
                conn.execute(
                    """
                    UPDATE agreed_decisions
                    SET status = 'SUPERSEDED', superseded_by_decision_id = ?
                    WHERE id = ?
                    """,
                    (new_dec_id, conflict["existing_decision_id"]),
                )
                self._insert_change(
                    conn,
                    case_id=conflict["case_id"],
                    actor_id=resolved_by,
                    actor_role=resolved_role,
                    change_type="decision_locked",
                    target=topic,
                    before_value=conflict["existing_position"],
                    after_value=conflict["incoming_claim"],
                    summary=f"Superseded {conflict['existing_decision_id']} with {new_dec_id}",
                    created_at=now,
                )
            self._insert_change(
                conn,
                case_id=conflict["case_id"],
                actor_id=resolved_by,
                actor_role=resolved_role,
                change_type="conflict_resolved",
                target=conflict_id,
                before_value="OPEN",
                after_value="RESOLVED (adopted new request)" if adopt_incoming else "RESOLVED (kept agreed decision)",
                summary=f"Conflict {conflict_id} resolved by {resolved_by}: {resolution_notes}",
                created_at=now,
            )
            updated = conn.execute("SELECT * FROM conflicts WHERE id = ?", (conflict_id,)).fetchone()
            return dict(updated)  # type: ignore[arg-type]

    # ------------------------------------------------------------------
    # Pull Requests, Tickets, Approvals & Feedback
    # ------------------------------------------------------------------
    def create_pull_request(
        self,
        case_id: str,
        branch_name: str,
        title: str,
        root_cause: str,
        diff_text: str,
        test_summary: str,
        tests_passed: bool,
    ) -> dict[str, Any]:
        """Store an AI-generated sandbox Pull Request awaiting human review."""
        pr_id = short_id("PR")
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO pull_requests (
                    id, case_id, branch_name, title, root_cause, diff_text,
                    test_summary, tests_passed, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'AWAITING_REVIEW', ?, ?)
                """,
                (
                    pr_id,
                    case_id,
                    branch_name,
                    title,
                    root_cause,
                    diff_text,
                    test_summary,
                    1 if tests_passed else 0,
                    now,
                    now,
                ),
            )
            self._insert_change(
                conn,
                case_id=case_id,
                actor_id="agent",
                actor_role="agent_service",
                change_type="pr_created",
                target=pr_id,
                before_value=None,
                after_value=f"{branch_name} (tests={'PASS' if tests_passed else 'FAIL'})",
                summary=f"Opened Pull Request {pr_id}: {title}",
                metadata={"root_cause": root_cause},
                created_at=now,
            )
            row = conn.execute("SELECT * FROM pull_requests WHERE id = ?", (pr_id,)).fetchone()
            return dict(row)  # type: ignore[arg-type]

    def get_pull_requests(self, case_id: str) -> list[dict[str, Any]]:
        """List pull requests linked to a case."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM pull_requests WHERE case_id = ? ORDER BY created_at DESC",
                (case_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def update_pr_status(self, pr_id: str, status: str, reviewer_id: str) -> dict[str, Any] | None:
        """Update pull request review outcome (MERGED / REJECTED / ROLLED_BACK)."""
        now = utc_now_iso()
        with self.connect() as conn:
            prev = conn.execute("SELECT * FROM pull_requests WHERE id = ?", (pr_id,)).fetchone()
            conn.execute(
                "UPDATE pull_requests SET status = ?, reviewer_id = ?, updated_at = ? WHERE id = ?",
                (status, reviewer_id, now, pr_id),
            )
            if prev:
                self._insert_change(
                    conn,
                    case_id=prev["case_id"],
                    actor_id=reviewer_id,
                    actor_role="engineer",
                    change_type="pr_reviewed",
                    target=pr_id,
                    before_value=prev["status"],
                    after_value=status,
                    summary=f"Pull Request {pr_id} {status.lower()} by {reviewer_id}",
                    created_at=now,
                )
            row = conn.execute("SELECT * FROM pull_requests WHERE id = ?", (pr_id,)).fetchone()
            return self._row_to_dict(row)

    def create_ticket(
        self,
        case_id: str,
        ticket_type: str,
        title: str,
        description: str,
        priority: str = "P2",
        acceptance_criteria: list[str] | None = None,
        investigation_dossier: dict[str, Any] | None = None,
        blocker_reason: str | None = None,
    ) -> dict[str, Any]:
        """Create an engineering ticket with full context, acceptance criteria, or dossier."""
        tkt_id = short_id("ENG")
        now = utc_now_iso()
        status = "BLOCKED" if blocker_reason else "OPEN"
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO tickets (
                    id, case_id, ticket_type, title, description, priority,
                    acceptance_criteria_json, investigation_dossier_json,
                    status, blocker_reason, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tkt_id,
                    case_id,
                    ticket_type,
                    title,
                    description,
                    priority,
                    json.dumps(acceptance_criteria or []),
                    json.dumps(investigation_dossier or {}),
                    status,
                    blocker_reason,
                    now,
                    now,
                ),
            )
            self._insert_change(
                conn,
                case_id=case_id,
                actor_id="agent",
                actor_role="agent_service",
                change_type="ticket_created",
                target=tkt_id,
                before_value=None,
                after_value=f"{status} ({priority})",
                summary=f"Created {ticket_type} ticket {tkt_id}: {title}",
                created_at=now,
            )
            row = conn.execute("SELECT * FROM tickets WHERE id = ?", (tkt_id,)).fetchone()
            return self._decode_ticket(row)  # type: ignore[arg-type]

    @staticmethod
    def _decode_ticket(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["acceptance_criteria"] = json.loads(d.pop("acceptance_criteria_json"))
        d["investigation_dossier"] = json.loads(d.pop("investigation_dossier_json"))
        return d

    def get_tickets(self, case_id: str) -> list[dict[str, Any]]:
        """Return engineering tickets associated with a case."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM tickets WHERE case_id = ? ORDER BY created_at DESC",
                (case_id,),
            ).fetchall()
            return [self._decode_ticket(r) for r in rows]

    def update_ticket_status(
        self,
        ticket_id: str,
        status: str,
        blocker_reason: str | None = None,
        actor_id: str = "engineer",
        actor_role: str = "engineer",
    ) -> dict[str, Any] | None:
        """Update engineering ticket lifecycle status."""
        now = utc_now_iso()
        with self.connect() as conn:
            prev = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
            conn.execute(
                "UPDATE tickets SET status = ?, blocker_reason = ?, updated_at = ? WHERE id = ?",
                (status, blocker_reason, now, ticket_id),
            )
            if prev and prev["status"] != status:
                self._insert_change(
                    conn,
                    case_id=prev["case_id"],
                    actor_id=actor_id,
                    actor_role=actor_role,
                    change_type="ticket_updated",
                    target=ticket_id,
                    before_value=prev["status"],
                    after_value=status,
                    summary=f"Ticket {ticket_id} moved from {prev['status']} to {status}",
                    created_at=now,
                )
            row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
            return self._decode_ticket(row) if row else None

    def create_approval(self, case_id: str, artifact_type: str, target_role: str) -> dict[str, Any]:
        """Register an HITL approval gate for PRD sign-off or policy exception."""
        app_id = short_id("APR")
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO approvals (
                    id, case_id, artifact_type, target_role, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'PENDING', ?, ?)
                """,
                (app_id, case_id, artifact_type, target_role, now, now),
            )
            self._insert_change(
                conn,
                case_id=case_id,
                actor_id="agent",
                actor_role="agent_service",
                change_type="approval_requested",
                target=app_id,
                before_value=None,
                after_value=f"PENDING ({target_role})",
                summary=f"Requested {target_role} approval ({app_id}) for {artifact_type}",
                created_at=now,
            )
            row = conn.execute("SELECT * FROM approvals WHERE id = ?", (app_id,)).fetchone()
            return dict(row)  # type: ignore[arg-type]

    def get_approvals(self, case_id: str) -> list[dict[str, Any]]:
        """List approval requests for a case."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM approvals WHERE case_id = ? ORDER BY created_at DESC",
                (case_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def resolve_approval(
        self,
        approval_id: str,
        status: str,
        approver_id: str,
        notes: str = "",
        approver_role: str = "pm",
    ) -> dict[str, Any] | None:
        """Record stakeholder approval or rejection decision."""
        now = utc_now_iso()
        with self.connect() as conn:
            prev = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
            conn.execute(
                """
                UPDATE approvals
                SET status = ?, approver_id = ?, notes = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, approver_id, notes, now, approval_id),
            )
            if prev:
                self._insert_change(
                    conn,
                    case_id=prev["case_id"],
                    actor_id=approver_id,
                    actor_role=approver_role,
                    change_type="approval_decided",
                    target=approval_id,
                    before_value=prev["status"],
                    after_value=status,
                    summary=f"Approval {approval_id} marked {status} by {approver_id}",
                    created_at=now,
                )
            row = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
            return self._row_to_dict(row)

    def add_feedback(
        self,
        case_id: str,
        ai_action: str,
        human_correction: str,
        reason: str,
        submitted_by: str,
        submitted_role: str,
    ) -> dict[str, Any]:
        """Store human correction of an incorrect AI decision for continuous learning."""
        fb_id = short_id("FB")
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO ai_feedback (
                    id, case_id, ai_action, human_correction, reason,
                    submitted_by, submitted_role, exported_to_eval, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (fb_id, case_id, ai_action, human_correction, reason, submitted_by, submitted_role, now),
            )
            self._insert_change(
                conn,
                case_id=case_id,
                actor_id=submitted_by,
                actor_role=submitted_role,
                change_type="feedback_recorded",
                target=fb_id,
                before_value=ai_action,
                after_value=human_correction,
                summary=f"Recorded human correction ({fb_id}) for continuous learning",
                created_at=now,
            )
            row = conn.execute("SELECT * FROM ai_feedback WHERE id = ?", (fb_id,)).fetchone()
            return dict(row)  # type: ignore[arg-type]

    def list_feedback(self, case_id: str | None = None) -> list[dict[str, Any]]:
        """List recorded AI corrections."""
        with self.connect() as conn:
            if case_id:
                rows = conn.execute(
                    "SELECT * FROM ai_feedback WHERE case_id = ? ORDER BY created_at DESC",
                    (case_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM ai_feedback ORDER BY created_at DESC").fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Observability, Follow-up Nudges & Audit Log
    # ------------------------------------------------------------------
    def log_audit(
        self,
        trace_id: str,
        actor_id: str,
        actor_role: str,
        event_type: str,
        payload: dict[str, Any],
        case_id: str | None = None,
        tool_name: str | None = None,
        model_tier: str | None = None,
        latency_ms: int = 0,
        tokens_used: int = 0,
        cost_usd: float = 0.0,
    ) -> None:
        """Write an append-only audit record for observability and compliance traceability."""
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_events (
                    trace_id, case_id, actor_id, actor_role, event_type,
                    tool_name, model_tier, latency_ms, tokens_used, cost_usd,
                    payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trace_id,
                    case_id,
                    actor_id,
                    actor_role,
                    event_type,
                    tool_name,
                    model_tier,
                    latency_ms,
                    tokens_used,
                    cost_usd,
                    json.dumps(payload),
                    utc_now_iso(),
                ),
            )

    def get_audit_events(self, case_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        """Fetch audit trace records (newest-last for a case, newest-first globally)."""
        with self.connect() as conn:
            if case_id:
                rows = conn.execute(
                    "SELECT * FROM audit_events WHERE case_id = ? ORDER BY id ASC LIMIT ?",
                    (case_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM audit_events ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["payload"] = json.loads(d.pop("payload_json"))
                out.append(d)
            return out

    def add_followup_nudge(
        self, case_id: str, target_role: str, reason: str, message: str
    ) -> dict[str, Any]:
        """Record an automated ownership follow-up nudge."""
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO followup_nudges (case_id, target_role, reason, message, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (case_id, target_role, reason, message, now),
            )
            row = conn.execute(
                "SELECT * FROM followup_nudges WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            return dict(row)  # type: ignore[arg-type]

    def get_followup_nudges(self, case_id: str) -> list[dict[str, Any]]:
        """Fetch follow-up nudges sent for a case."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM followup_nudges WHERE case_id = ? ORDER BY id DESC",
                (case_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Unified Change History (User-Facing Mutation Ledger)
    # ------------------------------------------------------------------
    @staticmethod
    def _insert_change(
        conn: sqlite3.Connection,
        case_id: str,
        actor_id: str,
        actor_role: str,
        change_type: str,
        target: str,
        before_value: str | None,
        after_value: str | None,
        summary: str,
        metadata: dict[str, Any] | None = None,
        created_at: str | None = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO case_changes (
                case_id, actor_id, actor_role, change_type, target,
                before_value, after_value, summary, metadata_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                case_id,
                actor_id,
                actor_role,
                change_type,
                target,
                before_value,
                after_value,
                summary,
                json.dumps(metadata or {}),
                created_at or utc_now_iso(),
            ),
        )

    def record_change(
        self,
        case_id: str,
        actor_id: str,
        actor_role: str,
        change_type: str,
        target: str,
        summary: str,
        before_value: str | None = None,
        after_value: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append an explicit user-visible change record for a raised concern."""
        now = utc_now_iso()
        with self.connect() as conn:
            self._insert_change(
                conn,
                case_id=case_id,
                actor_id=actor_id,
                actor_role=actor_role,
                change_type=change_type,
                target=target,
                before_value=before_value,
                after_value=after_value,
                summary=summary,
                metadata=metadata,
                created_at=now,
            )
            row = conn.execute(
                "SELECT * FROM case_changes WHERE case_id = ? ORDER BY id DESC LIMIT 1",
                (case_id,),
            ).fetchone()
            d = dict(row)  # type: ignore[arg-type]
            d["metadata"] = json.loads(d.pop("metadata_json"))
            return d

    def get_case_changes(self, case_id: str) -> list[dict[str, Any]]:
        """Return chronological history of all changes performed on a concern."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM case_changes WHERE case_id = ? ORDER BY id ASC",
                (case_id,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["metadata"] = json.loads(d.pop("metadata_json"))
                out.append(d)
            return out

    def get_case_bundle(self, case_id: str) -> dict[str, Any] | None:
        """Assemble full state view of a case for UI rendering, agent context, and evals."""
        case = self.get_case(case_id)
        if not case:
            return None
        return {
            "case": case,
            "context": self.get_case_context(case_id),
            "messages": self.get_messages(case_id),
            "changes": self.get_case_changes(case_id),
            "classification_history": self.get_classification_history(case_id),
            "latest_prd": self.get_latest_prd(case_id),
            "prd_versions": self.get_prd_versions(case_id),
            "agreed_decisions": self.get_agreed_decisions(case_id),
            "conflicts": self.get_conflicts(case_id),
            "pull_requests": self.get_pull_requests(case_id),
            "tickets": self.get_tickets(case_id),
            "approvals": self.get_approvals(case_id),
            "feedback": self.list_feedback(case_id),
            "followups": self.get_followup_nudges(case_id),
            "audit_events": self.get_audit_events(case_id, limit=250),
        }
