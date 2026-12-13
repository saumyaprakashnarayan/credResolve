"""
core/rbac.py — Deterministic RBAC & Safety Guardrails

WHAT:  Enforces role-based permissions, read-only SQL validation, sandbox-only
       file patching, and production-change blocks in Python code.
WHY:   LLM system prompts are probabilistic and vulnerable to prompt injection
       or sycophancy (e.g., user saying "urgent, bypass 7 PM compliance or
       auto-merge to prod!"). Security & RBAC MUST live in deterministic code.
WHO:   Separates `requester`, `pm`, `engineer`, `compliance_admin`, and `agent_service`.
WHEN:  Checked synchronously before every tool call and every API mutation.
HOW:   Looks up `policies.yaml` role matrices, validates SQL statements begin with
       SELECT/WITH without mutation keywords, and validates file paths against
       `allowed_patch_prefixes` inside the sandbox workspace only.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from core.config_loader import ConfigStore
from storage.database import DatabaseRepository


class PermissionDeniedError(PermissionError):
    """Raised when an actor or AI agent attempts an unauthorised action."""

    def __init__(self, actor_role: str, action: str, detail: str) -> None:
        self.actor_role = actor_role
        self.action = action
        self.detail = detail
        super().__init__(f"RBAC denied role='{actor_role}' action='{action}': {detail}")


class PolicyGuard:
    """Deterministic policy & RBAC gatekeeper backed by audit logging."""

    def __init__(self, config: ConfigStore, repo: DatabaseRepository) -> None:
        self.config = config
        self.repo = repo

    def has_permission(self, actor_role: str, permission: str) -> bool:
        roles = self.config.policies().get("roles", {})
        perms = roles.get(actor_role, {}).get("permissions", [])
        return permission in perms

    def require_permission(
        self,
        actor_id: str,
        actor_role: str,
        permission: str,
        trace_id: str = "sys",
        case_id: str | None = None,
    ) -> None:
        """Raise PermissionDeniedError and log an audit event if action is forbidden."""
        if not self.has_permission(actor_role, permission):
            detail = f"Role '{actor_role}' lacks required permission '{permission}'."
            self.repo.log_audit(
                trace_id=trace_id,
                case_id=case_id,
                actor_id=actor_id,
                actor_role=actor_role,
                event_type="rbac_denied",
                payload={"permission": permission, "detail": detail},
            )
            raise PermissionDeniedError(actor_role, permission, detail)

    def assert_readonly_sql(self, sql: str) -> None:
        """Reject any SQL query that is not a single read-only SELECT/WITH statement."""
        cleaned = sql.strip().rstrip(";")
        if ";" in cleaned:
            raise PermissionDeniedError(
                "agent_service", "read_db_readonly", "Multiple SQL statements are prohibited."
            )
        if not re.match(r"^(SELECT|WITH)\b", cleaned, re.IGNORECASE):
            raise PermissionDeniedError(
                "agent_service", "read_db_readonly", "Only SELECT/WITH read-only queries are allowed."
            )
        forbidden = self.config.policies().get("sandbox_guardrails", {}).get(
            "forbidden_sql_keywords", []
        )
        for kw in forbidden:
            if re.search(rf"\b{re.escape(kw)}\b", cleaned, re.IGNORECASE):
                raise PermissionDeniedError(
                    "agent_service",
                    "read_db_readonly",
                    f"Forbidden SQL keyword '{kw}' detected in read-only query.",
                )

    def assert_sandbox_patch_allowed(self, relative_file_path: str) -> None:
        """Ensure autonomous patches can only touch allowlisted sandbox files."""
        norm = Path(relative_file_path).as_posix().lstrip("./")
        if ".." in Path(norm).parts or norm.startswith("/"):
            raise PermissionDeniedError(
                "agent_service",
                "patch_sandbox_branch",
                f"Path traversal or absolute path '{relative_file_path}' is prohibited.",
            )
        allowed = self.config.policies().get("sandbox_guardrails", {}).get(
            "allowed_patch_prefixes", []
        )
        if not any(norm == prefix or norm.startswith(prefix) for prefix in allowed):
            raise PermissionDeniedError(
                "agent_service",
                "patch_sandbox_branch",
                f"File '{norm}' is outside sandbox auto-fix allowlist {allowed}.",
            )

    def assert_no_production_write(self, target_env: str = "sandbox") -> None:
        """Block any call targeting production."""
        guard = self.config.policies().get("sandbox_guardrails", {})
        if guard.get("forbid_direct_production_writes", True) and target_env != "sandbox":
            raise PermissionDeniedError(
                "agent_service",
                "write_production",
                "Direct production modifications are strictly forbidden; use sandbox PR review.",
            )
