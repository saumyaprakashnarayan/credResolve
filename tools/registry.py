"""
tools/registry.py — Schema-Validated, RBAC-Guarded, Audited Tool Dispatcher

WHAT:  Central tool registry that validates inputs with JSON Schema, checks RBAC
       permissions via PolicyGuard, supports live failure injection, tracks
       execution latency, and logs every call/outcome to `audit_events`.
WHY:   Decouples LLM reasoning from tool execution so invalid model arguments,
       unauthorised tool invocations, and transient tool faults are caught
       deterministically without crashing the platform.
HOW:   Each tool is registered as a `ToolSpec(name, description, permission,
       parameters_schema, handler)`. Calling `execute(...)` runs validation ->
       RBAC -> failure-injection check -> handler -> audit log.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

import jsonschema

from core.rbac import PermissionDeniedError, PolicyGuard
from storage.database import DatabaseRepository


@dataclass
class ToolSpec:
    name: str
    description: str
    permission: str
    parameters_schema: dict[str, Any]
    handler: Callable[..., dict[str, Any]]


class ToolRegistry:
    """Registry and safe executor for autonomous platform tools."""

    def __init__(self, guard: PolicyGuard, repo: DatabaseRepository) -> None:
        self.guard = guard
        self.repo = repo
        self._tools: dict[str, ToolSpec] = {}
        self.failure_mode: str = "none"  # none | tool_timeout | db_error | test_failure | invalid_llm_json

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def describe_for_llm(self) -> list[dict[str, Any]]:
        """Return OpenAI/tool-calling compatible function definitions."""
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters_schema,
                },
            }
            for t in self._tools.values()
        ]

    def execute(
        self,
        tool_name: str,
        args: dict[str, Any],
        actor_id: str = "agent",
        actor_role: str = "agent_service",
        trace_id: str = "sys",
        case_id: str | None = None,
    ) -> dict[str, Any]:
        """Validate, authorize, execute, time, and audit a single tool call."""
        t0 = time.perf_counter()
        spec = self._tools.get(tool_name)
        if not spec:
            return {"ok": False, "error": f"Unknown tool '{tool_name}'."}

        try:
            self.guard.require_permission(
                actor_id=actor_id,
                actor_role=actor_role,
                permission=spec.permission,
                trace_id=trace_id,
                case_id=case_id,
            )
            jsonschema.validate(instance=args, schema=spec.parameters_schema)
            allowed_props = spec.parameters_schema.get("properties", {})
            call_args = {k: v for k, v in args.items() if k in allowed_props}

            # Live failure injection hooks for evaluation testing (Section 6)
            if self.failure_mode == "tool_timeout" and tool_name in {"query_logs", "query_sandbox_db"}:
                raise TimeoutError(f"Simulated timeout executing '{tool_name}'.")
            if self.failure_mode == "db_error" and tool_name == "query_sandbox_db":
                raise RuntimeError("Simulated database connection reset during query.")

            result = spec.handler(**call_args)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            self.repo.log_audit(
                trace_id=trace_id,
                case_id=case_id,
                actor_id=actor_id,
                actor_role=actor_role,
                event_type="tool_call",
                tool_name=tool_name,
                latency_ms=latency_ms,
                payload={"args": args, "ok": True, "result_preview": str(result)[:500]},
            )
            return {"ok": True, "tool": tool_name, "latency_ms": latency_ms, "data": result}

        except PermissionDeniedError as exc:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            return {"ok": False, "tool": tool_name, "error_type": "rbac_denied", "error": str(exc), "latency_ms": latency_ms}
        except jsonschema.ValidationError as exc:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            self.repo.log_audit(
                trace_id=trace_id,
                case_id=case_id,
                actor_id=actor_id,
                actor_role=actor_role,
                event_type="tool_validation_error",
                tool_name=tool_name,
                latency_ms=latency_ms,
                payload={"args": args, "error": exc.message},
            )
            return {"ok": False, "tool": tool_name, "error_type": "validation_error", "error": exc.message, "latency_ms": latency_ms}
        except Exception as exc:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            self.repo.log_audit(
                trace_id=trace_id,
                case_id=case_id,
                actor_id=actor_id,
                actor_role=actor_role,
                event_type="tool_error",
                tool_name=tool_name,
                latency_ms=latency_ms,
                payload={"args": args, "error": str(exc)},
            )
            return {"ok": False, "tool": tool_name, "error_type": "execution_error", "error": str(exc), "latency_ms": latency_ms}
