"""
tools/platform_tools.py — Concrete Investigation, Engineering & PM Tools

WHAT:  Registers all domain tools exposed to the autonomous agent:
       - Knowledge & Compliance: `search_knowledge`, `check_business_rules`, `search_similar_cases`
       - Investigation (read-only): `query_logs`, `query_sandbox_db`, `search_code`, `read_code`, `inspect_config`, `run_repro`
       - Engineering (sandbox-only): `propose_and_test_patch`, `rollback_sandbox_patch`, `create_pull_request`, `create_engineering_ticket`, `escalate_case`
       - PM & Governance: `update_classification`, `draft_or_update_prd`, `lock_agreed_decision`, `detect_and_record_conflict`, `request_approval`
WHY:   Every capability required in Sections 2B–2F maps directly to an auditable,
       schema-validated, RBAC-gated tool rather than hallucinated prose.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from core.config_loader import ConfigStore
from core.rbac import PolicyGuard
from storage.database import DatabaseRepository
from storage.knowledge import KnowledgeService
from tools.git_sandbox import GitSandboxManager
from tools.registry import ToolRegistry, ToolSpec

BASE_DIR = Path(__file__).resolve().parent.parent
SANDBOX_DIR = BASE_DIR / "sandbox_app"


def build_tool_registry(
    repo: DatabaseRepository,
    kb: KnowledgeService,
    config: ConfigStore,
    guard: PolicyGuard,
    sandbox: GitSandboxManager,
) -> ToolRegistry:
    """Instantiate and register all platform tools."""
    reg = ToolRegistry(guard=guard, repo=repo)

    # ------------------------------------------------------------------
    # Knowledge & Business Rule Tools
    # ------------------------------------------------------------------
    def _search_knowledge(query: str, include_deprecated: bool = False) -> dict[str, Any]:
        return kb.search(query=query, limit=5, include_deprecated=include_deprecated)

    reg.register(
        ToolSpec(
            name="search_knowledge",
            description="Search tiered knowledge base (business rules, product docs, resolved bugs, historical PRDs, AI feedback lessons). Automatically flags deprecated docs.",
            permission="search_knowledge",
            parameters_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "include_deprecated": {"type": "boolean"},
                },
                "required": ["query"],
            },
            handler=_search_knowledge,
        )
    )

    def _check_business_rules(keyword: str = "") -> dict[str, Any]:
        rules = config.business_rules()
        if not keyword:
            return {"rules": rules}
        kw = keyword.lower()
        matched = [
            r
            for r in rules
            if kw in r["domain"].lower()
            or kw in r["title"].lower()
            or kw in r["summary"].lower()
        ]
        return {"rules": matched or rules}

    reg.register(
        ToolSpec(
            name="check_business_rules",
            description="Inspect authoritative organisation compliance and accounting rules in config/business_rules.yaml.",
            permission="search_knowledge",
            parameters_schema={
                "type": "object",
                "properties": {"keyword": {"type": "string"}},
            },
            handler=_check_business_rules,
        )
    )

    def _search_similar_cases(case_id: str, query: str) -> dict[str, Any]:
        return {"matches": kb.find_similar_cases(query=query, exclude_case_id=case_id)}

    reg.register(
        ToolSpec(
            name="search_similar_cases",
            description="Check whether the current request is a duplicate or recurring issue based on prior cases.",
            permission="search_knowledge",
            parameters_schema={
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                    "query": {"type": "string"},
                },
                "required": ["case_id", "query"],
            },
            handler=_search_similar_cases,
        )
    )

    # ------------------------------------------------------------------
    # Sandbox Investigation Tools (Read-Only)
    # ------------------------------------------------------------------
    def _query_logs(service: str = "", level: str = "", limit: int = 20) -> dict[str, Any]:
        log_path = SANDBOX_DIR / "logs" / "app.log"
        if not log_path.exists():
            return {"entries": []}
        entries = []
        for line in log_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            if service and item.get("service") != service:
                continue
            if level and item.get("level") != level.upper():
                continue
            entries.append(item)
        return {"entries": entries[-limit:]}

    reg.register(
        ToolSpec(
            name="query_logs",
            description="Query structured JSONL application logs for services (collections, dialer, whatsapp, reconciliation).",
            permission="read_logs",
            parameters_schema={
                "type": "object",
                "properties": {
                    "service": {"type": "string"},
                    "level": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                },
            },
            handler=_query_logs,
        )
    )

    def _query_sandbox_db(sql: str) -> dict[str, Any]:
        guard.assert_readonly_sql(sql)
        db_path = Path(os.getenv("SANDBOX_DB_PATH", str(BASE_DIR / "data" / "sandbox.db")))
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(sql).fetchall()
            return {"rows": [dict(r) for r in rows[:50]]}
        finally:
            conn.close()

    reg.register(
        ToolSpec(
            name="query_sandbox_db",
            description="Execute a read-only SELECT/WITH SQL query against sandbox.db (tables: loans, payments, call_logs).",
            permission="read_db_readonly",
            parameters_schema={
                "type": "object",
                "properties": {"sql": {"type": "string"}},
                "required": ["sql"],
            },
            handler=_query_sandbox_db,
        )
    )

    def _search_code(query: str) -> dict[str, Any]:
        hits = []
        q = query.lower()
        for path in sorted(SANDBOX_DIR.rglob("*")):
            if path.is_file() and path.suffix in {".py", ".json"} and "__pycache__" not in path.parts:
                rel = path.relative_to(SANDBOX_DIR).as_posix()
                for idx, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                    if q in line.lower():
                        hits.append({"file": rel, "line": idx, "text": line.strip()})
        return {"hits": hits[:40]}

    reg.register(
        ToolSpec(
            name="search_code",
            description="Search sandbox_app source code and config files for a symbol or keyword.",
            permission="read_code",
            parameters_schema={
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
            handler=_search_code,
        )
    )

    def _read_code(file_path: str, start_line: int = 1, end_line: int = 120) -> dict[str, Any]:
        norm = Path(file_path).as_posix().lstrip("./")
        target = (SANDBOX_DIR / norm).resolve()
        if SANDBOX_DIR.resolve() not in target.parents or not target.exists():
            return {"error": f"File not found inside sandbox_app: {file_path}"}
        lines = target.read_text(encoding="utf-8").splitlines()
        sliced = [
            f"{i}: {lines[i - 1]}"
            for i in range(max(1, start_line), min(len(lines), end_line) + 1)
        ]
        return {"file": norm, "content": "\n".join(sliced)}

    reg.register(
        ToolSpec(
            name="read_code",
            description="Read a source or config file inside sandbox_app by relative path.",
            permission="read_code",
            parameters_schema={
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "start_line": {"type": "integer", "minimum": 1},
                    "end_line": {"type": "integer", "minimum": 1},
                },
                "required": ["file_path"],
            },
            handler=_read_code,
        )
    )

    def _inspect_config(config_name: str) -> dict[str, Any]:
        target = (SANDBOX_DIR / "config" / Path(config_name).name).resolve()
        if not target.exists():
            return {"error": f"Config '{config_name}' not found."}
        return {"config_name": target.name, "data": json.loads(target.read_text(encoding="utf-8"))}

    reg.register(
        ToolSpec(
            name="inspect_config",
            description="Inspect a JSON service configuration in sandbox_app/config/ (dialer_config.json, whatsapp_config.json).",
            permission="read_code",
            parameters_schema={
                "type": "object",
                "properties": {"config_name": {"type": "string"}},
                "required": ["config_name"],
            },
            handler=_inspect_config,
        )
    )

    def _run_repro(case_id: str, test_target: str = "sandbox_app/tests") -> dict[str, Any]:
        return sandbox.run_tests(case_id=case_id, test_target=test_target)

    reg.register(
        ToolSpec(
            name="run_repro",
            description="Run sandbox pytest suite in an isolated workspace to reproduce or verify behavior.",
            permission="run_repro",
            parameters_schema={
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                    "test_target": {"type": "string"},
                },
                "required": ["case_id"],
            },
            handler=_run_repro,
        )
    )

    # ------------------------------------------------------------------
    # Engineering Fix & Escalation Tools
    # ------------------------------------------------------------------
    def _propose_and_test_patch(
        case_id: str,
        file_path: str,
        search_text: str,
        replace_text: str,
        test_target: str = "sandbox_app/tests",
        rationale: str = "",
    ) -> dict[str, Any]:
        case = repo.get_case(case_id)
        attempts = (case["fix_attempts"] if case else 0) + 1
        repo.update_case_fields(case_id, fix_attempts=attempts)
        res = sandbox.apply_patch_and_test(
            case_id=case_id,
            relative_file=file_path,
            search_text=search_text,
            replace_text=replace_text,
            test_target=test_target,
            force_test_failure=(reg.failure_mode == "test_failure"),
        )
        res["fix_attempts"] = attempts
        res["rationale"] = rationale
        if res.get("ok"):
            repo.record_change(
                case_id=case_id,
                actor_id="agent",
                actor_role="agent_service",
                change_type="code_patched",
                target=file_path,
                before_value=search_text,
                after_value=res.get("diff", ""),
                summary=(
                    f"Patched {file_path} on branch {res.get('branch')} "
                    f"(attempt #{attempts}, tests {'passed' if res.get('tests_passed') else 'failed'})"
                ),
                metadata={"tests_passed": res.get("tests_passed"), "attempt": attempts, "rationale": rationale},
            )
        return res

    reg.register(
        ToolSpec(
            name="propose_and_test_patch",
            description="Apply a code fix inside an isolated sandbox git branch and run pytest to verify it.",
            permission="patch_sandbox_branch",
            parameters_schema={
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                    "file_path": {"type": "string"},
                    "search_text": {"type": "string"},
                    "replace_text": {"type": "string"},
                    "test_target": {"type": "string"},
                    "rationale": {"type": "string"},
                },
                "required": ["case_id", "file_path", "search_text", "replace_text"],
            },
            handler=_propose_and_test_patch,
        )
    )

    def _rollback_sandbox_patch(case_id: str) -> dict[str, Any]:
        res = sandbox.rollback(case_id=case_id)
        repo.record_change(
            case_id=case_id,
            actor_id="agent",
            actor_role="agent_service",
            change_type="code_rolled_back",
            target=f"fix/{case_id.lower()}",
            before_value="uncommitted sandbox patch",
            after_value="clean baseline branch",
            summary="Rolled back uncommitted sandbox patch edits after test failure",
        )
        return res

    reg.register(
        ToolSpec(
            name="rollback_sandbox_patch",
            description="Revert uncommitted edits in the case sandbox git workspace after test failure.",
            permission="patch_sandbox_branch",
            parameters_schema={
                "type": "object",
                "properties": {"case_id": {"type": "string"}},
                "required": ["case_id"],
            },
            handler=_rollback_sandbox_patch,
        )
    )

    def _create_pull_request(
        case_id: str,
        title: str,
        root_cause: str,
        diff_text: str,
        test_summary: str,
        tests_passed: bool,
    ) -> dict[str, Any]:
        pr = repo.create_pull_request(
            case_id=case_id,
            branch_name=f"fix/{case_id.lower()}",
            title=title,
            root_cause=root_cause,
            diff_text=diff_text,
            test_summary=test_summary,
            tests_passed=tests_passed,
        )
        repo.update_case_fields(case_id, status="AWAITING_REVIEW", waiting_on_role="engineer")
        return pr

    reg.register(
        ToolSpec(
            name="create_pull_request",
            description="Create a sandbox Pull Request for human engineering review (never merges to production).",
            permission="open_pr_for_review",
            parameters_schema={
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                    "title": {"type": "string"},
                    "root_cause": {"type": "string"},
                    "diff_text": {"type": "string"},
                    "test_summary": {"type": "string"},
                    "tests_passed": {"type": "boolean"},
                },
                "required": ["case_id", "title", "root_cause", "diff_text", "test_summary", "tests_passed"],
            },
            handler=_create_pull_request,
        )
    )

    def _create_engineering_ticket(
        case_id: str,
        ticket_type: str,
        title: str,
        description: str,
        priority: str = "P2",
        acceptance_criteria: list[str] | None = None,
        investigation_dossier: dict[str, Any] | None = None,
        blocker_reason: str | None = None,
    ) -> dict[str, Any]:
        return repo.create_ticket(
            case_id=case_id,
            ticket_type=ticket_type,
            title=title,
            description=description,
            priority=priority,
            acceptance_criteria=acceptance_criteria,
            investigation_dossier=investigation_dossier,
            blocker_reason=blocker_reason,
        )

    reg.register(
        ToolSpec(
            name="create_engineering_ticket",
            description="Create an actionable engineering ticket with acceptance criteria or investigation dossier.",
            permission="create_ticket",
            parameters_schema={
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                    "ticket_type": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "priority": {"type": "string"},
                    "acceptance_criteria": {"type": "array", "items": {"type": "string"}},
                    "investigation_dossier": {"type": "object"},
                    "blocker_reason": {"type": ["string", "null"]},
                },
                "required": ["case_id", "ticket_type", "title", "description"],
            },
            handler=_create_engineering_ticket,
        )
    )

    def _escalate_case(
        case_id: str, reason: str, investigation_dossier: dict[str, Any]
    ) -> dict[str, Any]:
        sandbox.rollback(case_id)
        repo.record_change(
            case_id=case_id,
            actor_id="agent",
            actor_role="agent_service",
            change_type="code_rolled_back",
            target=f"fix/{case_id.lower()}",
            before_value="failed patch candidate",
            after_value="clean baseline branch",
            summary="Rolled back sandbox edits before escalating to human engineer",
        )
        ticket = repo.create_ticket(
            case_id=case_id,
            ticket_type="engineering_bug",
            title=f"[Escalated] {reason[:80]}",
            description=reason,
            priority="P1",
            investigation_dossier=investigation_dossier,
        )
        repo.update_case_fields(
            case_id,
            status="ESCALATED",
            waiting_on_role="engineer",
            change_summary=f"Escalated to engineer: {reason}",
        )
        return {"escalated": True, "ticket": ticket, "reason": reason}

    reg.register(
        ToolSpec(
            name="escalate_case",
            description="Escalate an unresolved bug/issue to a human engineer with full diagnostic dossier and clean sandbox rollback.",
            permission="escalate_case",
            parameters_schema={
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                    "reason": {"type": "string"},
                    "investigation_dossier": {"type": "object"},
                },
                "required": ["case_id", "reason", "investigation_dossier"],
            },
            handler=_escalate_case,
        )
    )

    # ------------------------------------------------------------------
    # Classification, PM/PRD & Conflict Governance Tools
    # ------------------------------------------------------------------
    def _update_classification(
        case_id: str,
        classification: str,
        confidence: float,
        rationale: str,
        evidence_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        valid = config.workflows().get("classifications", [])
        if classification not in valid:
            return {"error": f"Invalid classification '{classification}'. Must be one of {valid}"}
        return repo.record_classification(
            case_id=case_id,
            new_label=classification,
            confidence=confidence,
            rationale=rationale,
            evidence_refs=evidence_refs or [],
            triggered_by="agent_service",
        )

    reg.register(
        ToolSpec(
            name="update_classification",
            description="Record initial classification or reclassify request with explicit rationale and evidence citations.",
            permission="search_knowledge",
            parameters_schema={
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                    "classification": {"type": "string"},
                    "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                    "rationale": {"type": "string"},
                    "evidence_refs": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["case_id", "classification", "confidence", "rationale"],
            },
            handler=_update_classification,
        )
    )

    def _draft_or_update_prd(
        case_id: str, sections: dict[str, Any], approval_status: str = "draft"
    ) -> dict[str, Any]:
        return repo.save_prd_version(
            case_id=case_id,
            sections=sections,
            author_id="agent",
            approval_status=approval_status,
        )

    reg.register(
        ToolSpec(
            name="draft_or_update_prd",
            description="Save a new versioned PRD without erasing prior versions or locked decisions.",
            permission="draft_prd",
            parameters_schema={
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                    "sections": {"type": "object"},
                    "approval_status": {"type": "string"},
                },
                "required": ["case_id", "sections"],
            },
            handler=_draft_or_update_prd,
        )
    )

    def _detect_and_record_conflict(
        case_id: str,
        existing_decision_id: str | None,
        existing_position: str,
        existing_owner: str,
        incoming_claim: str,
        incoming_owner: str,
        incoming_role: str,
        impact_summary: str,
    ) -> dict[str, Any]:
        conflict = repo.record_conflict(
            case_id=case_id,
            existing_decision_id=existing_decision_id,
            existing_position=existing_position,
            existing_owner=existing_owner,
            incoming_claim=incoming_claim,
            incoming_owner=incoming_owner,
            incoming_role=incoming_role,
            impact_summary=impact_summary,
        )
        repo.update_case_fields(case_id, status="BLOCKED_ON_CONFLICT", waiting_on_role="pm")
        return conflict

    reg.register(
        ToolSpec(
            name="detect_and_record_conflict",
            description="Record a contradiction against an agreed decision or compliance rule without overwriting previously agreed decisions.",
            permission="detect_conflict",
            parameters_schema={
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                    "existing_decision_id": {"type": ["string", "null"]},
                    "existing_position": {"type": "string"},
                    "existing_owner": {"type": "string"},
                    "incoming_claim": {"type": "string"},
                    "incoming_owner": {"type": "string"},
                    "incoming_role": {"type": "string"},
                    "impact_summary": {"type": "string"},
                },
                "required": [
                    "case_id",
                    "existing_position",
                    "existing_owner",
                    "incoming_claim",
                    "incoming_owner",
                    "incoming_role",
                    "impact_summary",
                ],
            },
            handler=_detect_and_record_conflict,
        )
    )

    def _request_approval(case_id: str, artifact_type: str, target_role: str) -> dict[str, Any]:
        apr = repo.create_approval(case_id=case_id, artifact_type=artifact_type, target_role=target_role)
        repo.update_case_fields(case_id, status="AWAITING_APPROVAL", waiting_on_role=target_role)
        return apr

    reg.register(
        ToolSpec(
            name="request_approval",
            description="Create an HITL approval gate for PRD sign-off or compliance exception.",
            permission="draft_prd",
            parameters_schema={
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                    "artifact_type": {"type": "string"},
                    "target_role": {"type": "string"},
                },
                "required": ["case_id", "artifact_type", "target_role"],
            },
            handler=_request_approval,
        )
    )

    return reg
