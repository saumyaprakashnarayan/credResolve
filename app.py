"""
app.py — Flask Control Plane API & Web Console Server

WHAT:  Exposes REST endpoints for case intake, multi-thread messaging, HITL
       approvals, conflict resolution, PR review, post-delivery validation,
       ownership follow-ups, AI feedback learning, failure injection, live
       workflow configuration, and eval execution — plus serves the SPA UI.
WHY:   Provides a clean, inspectable HTTP boundary where RBAC (`PolicyGuard`),
       persistence (`DatabaseRepository`), and dynamic agent execution
       (`AgentOrchestrator`) work together synchronously with zero magic.
HOW:   Uses Flask's application factory `create_app(...)` so both production
       (`python app.py` / Gunicorn) and `pytest` API integration tests instantiate
       isolated databases and sandbox directories cleanly.

TRADEOFF:
  - Chosen: Flask 3.0 WSGI server vs FastAPI/ASGI.
    Pros: Zero extra install overhead in this environment, trivial sync SQLite
          integration, straightforward live editing during interviews.
    Cons: Lacks automatic OpenAPI/Swagger UI and async SSE concurrency (handled
          cleanly via clean JSON schema validation in `ToolRegistry` and fast turns).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from flask import Flask, jsonify, render_template, request
from werkzeug.middleware.proxy_fix import ProxyFix

from agent.llm_client import LLMRouter
from agent.orchestrator import AgentOrchestrator
from core.config_loader import ConfigStore
from core.env_loader import load_env_file
from core.ownership import OwnershipEngine
from core.rbac import PermissionDeniedError, PolicyGuard
from knowledge.seed_knowledge import seed_knowledge_base
from sandbox_app.sample_data import seed_sandbox
from storage.database import DatabaseRepository
from storage.knowledge import KnowledgeService
from tools.git_sandbox import GitSandboxManager
from tools.platform_tools import build_tool_registry

BASE_DIR = Path(__file__).resolve().parent


def create_app(
    app_db_path: str | Path | None = None,
    sandbox_db_path: str | Path | None = None,
    sandbox_runs_dir: str | Path | None = None,
) -> Flask:
    """Create and wire the Flask application and all domain services."""
    load_env_file()
    if sandbox_db_path:
        os.environ["SANDBOX_DB_PATH"] = str(sandbox_db_path)
    seed_sandbox(db_path=sandbox_db_path)

    repo = DatabaseRepository(db_path=app_db_path)
    config = ConfigStore()
    guard = PolicyGuard(config, repo)
    kb = KnowledgeService(repo)
    seed_knowledge_base(kb, config)
    sandbox = GitSandboxManager(guard, runs_dir=sandbox_runs_dir)
    registry = build_tool_registry(repo, kb, config, guard, sandbox)
    llm = LLMRouter(config)
    orchestrator = AgentOrchestrator(repo, kb, config, guard, registry, llm)
    ownership = OwnershipEngine(repo, config, guard, sandbox)

    app = Flask(
        __name__,
        template_folder=str(BASE_DIR / "web" / "templates"),
        static_folder=str(BASE_DIR / "web" / "static"),
    )
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # type: ignore[method-assign]
    app.config["SERVICES"] = {
        "repo": repo,
        "config": config,
        "guard": guard,
        "kb": kb,
        "sandbox": sandbox,
        "registry": registry,
        "llm": llm,
        "orchestrator": orchestrator,
        "ownership": ownership,
    }

    @app.errorhandler(PermissionDeniedError)
    def _handle_rbac(err: PermissionDeniedError):
        return jsonify({"error": "rbac_denied", "message": str(err)}), 403

    @app.errorhandler(ValueError)
    def _handle_value_error(err: ValueError):
        return jsonify({"error": "bad_request", "message": str(err)}), 400

    @app.errorhandler(500)
    def _handle_server_error(_err: Any):
        return jsonify({"error": "internal_error", "message": "Internal server error"}), 500

    @app.after_request
    def _security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        # Allow local static/Live-Server previews to reach the Flask API seamlessly
        response.headers.setdefault("Access-Control-Allow-Origin", os.getenv("CORS_ALLOW_ORIGIN", "*"))
        response.headers.setdefault("Access-Control-Allow-Methods", "GET, POST, PUT, OPTIONS")
        response.headers.setdefault("Access-Control-Allow-Headers", "Content-Type")
        return response

    @app.route("/api/<path:_subpath>", methods=["OPTIONS"])
    def _api_preflight(_subpath: str):
        return ("", 204)

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/healthz")
    def healthz():
        # Verify SQLite persistence is reachable for container/load-balancer readiness probes
        repo.list_cases()
        return jsonify({"status": "ok", "ready": True})

    @app.get("/api/health")
    def health():
        return jsonify(
            {
                "status": "ok",
                "llm_provider": llm.active_provider(),
                "failure_mode": registry.failure_mode,
                "case_count": len(repo.list_cases()),
            }
        )

    @app.get("/api/cases")
    def list_cases():
        return jsonify({"cases": repo.list_cases()})

    @app.post("/api/cases")
    def create_case():
        body = request.get_json(force=True) or {}
        title = (body.get("title") or "").strip()
        description = (body.get("description") or "").strip()
        actor_id = (body.get("actor_id") or "ops_user").strip()
        actor_role = (body.get("actor_role") or "requester").strip()
        if not description:
            return jsonify({"error": "description is required"}), 400
        if not title:
            title = description[:60]
        bundle = orchestrator.create_and_run_case(
            title=title,
            description=description,
            requester_id=actor_id,
            actor_role=actor_role,
        )
        return jsonify(bundle), 201

    @app.get("/api/cases/<case_id>")
    def get_case(case_id: str):
        bundle = repo.get_case_bundle(case_id)
        if not bundle:
            return jsonify({"error": "Case not found"}), 404
        return jsonify(bundle)

    @app.get("/api/cases/<case_id>/changes")
    def get_case_changes(case_id: str):
        if not repo.get_case(case_id):
            return jsonify({"error": "Case not found"}), 404
        return jsonify({"case_id": case_id, "changes": repo.get_case_changes(case_id)})

    @app.post("/api/cases/<case_id>/messages")
    def post_message(case_id: str):
        body = request.get_json(force=True) or {}
        content = (body.get("content") or "").strip()
        if not content:
            return jsonify({"error": "content is required"}), 400
        bundle = orchestrator.post_user_message(
            case_id=case_id,
            sender_id=(body.get("actor_id") or "ops_user").strip(),
            sender_role=(body.get("actor_role") or "requester").strip(),
            content=content,
            thread_type=(body.get("thread_type") or "requester").strip(),
        )
        return jsonify(bundle)

    @app.post("/api/cases/<case_id>/approvals/<approval_id>")
    def resolve_approval(case_id: str, approval_id: str):
        body = request.get_json(force=True) or {}
        bundle = orchestrator.submit_approval(
            case_id=case_id,
            approval_id=approval_id,
            approver_id=(body.get("actor_id") or "pm_lead").strip(),
            approver_role=(body.get("actor_role") or "pm").strip(),
            approved=bool(body.get("approved", True)),
            notes=(body.get("notes") or "").strip(),
        )
        return jsonify(bundle)

    @app.post("/api/cases/<case_id>/conflicts/<conflict_id>/resolve")
    def resolve_conflict(case_id: str, conflict_id: str):
        body = request.get_json(force=True) or {}
        bundle = orchestrator.resolve_conflict(
            case_id=case_id,
            conflict_id=conflict_id,
            resolver_id=(body.get("actor_id") or "pm_lead").strip(),
            resolver_role=(body.get("actor_role") or "pm").strip(),
            resolution_notes=(body.get("notes") or "Resolved via stakeholder alignment").strip(),
            adopt_incoming=bool(body.get("adopt_incoming", False)),
        )
        return jsonify(bundle)

    @app.post("/api/cases/<case_id>/prs/<pr_id>/review")
    def review_pr(case_id: str, pr_id: str):
        body = request.get_json(force=True) or {}
        bundle = ownership.mark_pr_reviewed_and_delivered(
            case_id=case_id,
            pr_id=pr_id,
            reviewer_id=(body.get("actor_id") or "eng_lead").strip(),
            reviewer_role=(body.get("actor_role") or "engineer").strip(),
            merge=bool(body.get("merge", True)),
        )
        return jsonify(bundle)

    @app.post("/api/cases/<case_id>/tickets/<ticket_id>/complete")
    def complete_ticket(case_id: str, ticket_id: str):
        body = request.get_json(force=True) or {}
        bundle = ownership.mark_ticket_done(
            case_id=case_id,
            ticket_id=ticket_id,
            actor_id=(body.get("actor_id") or "eng_lead").strip(),
            actor_role=(body.get("actor_role") or "engineer").strip(),
        )
        return jsonify(bundle)

    @app.post("/api/cases/<case_id>/validate")
    def validate_delivery(case_id: str):
        body = request.get_json(force=True) or {}
        bundle = ownership.confirm_or_reopen(
            case_id=case_id,
            actor_id=(body.get("actor_id") or "ops_user").strip(),
            actor_role=(body.get("actor_role") or "requester").strip(),
            resolved=bool(body.get("resolved", True)),
            notes=(body.get("notes") or "").strip(),
        )
        return jsonify(bundle)

    @app.post("/api/cases/<case_id>/feedback")
    def submit_feedback(case_id: str):
        body = request.get_json(force=True) or {}
        res = orchestrator.submit_feedback(
            case_id=case_id,
            ai_action=(body.get("ai_action") or "").strip(),
            human_correction=(body.get("human_correction") or "").strip(),
            reason=(body.get("reason") or "").strip(),
            submitted_by=(body.get("actor_id") or "pm_lead").strip(),
            submitted_role=(body.get("actor_role") or "pm").strip(),
        )
        return jsonify(res), 201

    @app.post("/api/followups/sweep")
    def followup_sweep():
        nudges = ownership.run_followup_sweep()
        return jsonify({"nudges": nudges, "count": len(nudges)})

    @app.get("/api/knowledge")
    def get_knowledge():
        q = (request.args.get("q") or "").strip()
        inc_dep = request.args.get("include_deprecated", "false").lower() == "true"
        if q:
            return jsonify(kb.search(q, limit=10, include_deprecated=inc_dep))
        return jsonify({"results": kb.list_items(include_deprecated=inc_dep), "deprecated_warnings": []})

    @app.get("/api/config/workflows")
    def get_workflows():
        raw = (config.config_dir / "workflows.yaml").read_text(encoding="utf-8")
        return jsonify({"yaml": raw, "parsed": config.workflows()})

    @app.put("/api/config/workflows")
    def update_workflows():
        body = request.get_json(force=True) or {}
        actor_id = (body.get("actor_id") or "admin").strip()
        actor_role = (body.get("actor_role") or "requester").strip()
        guard.require_permission(actor_id, actor_role, "modify_workflow")
        raw_yaml = body.get("yaml") or ""
        parsed = yaml.safe_load(raw_yaml)
        if not isinstance(parsed, dict) or "states" not in parsed:
            return jsonify({"error": "Invalid workflows YAML (missing 'states')"}), 400
        (config.config_dir / "workflows.yaml").write_text(raw_yaml, encoding="utf-8")
        return jsonify({"ok": True, "parsed": config.workflows()})

    @app.post("/api/failure-injection")
    def set_failure_injection():
        body = request.get_json(force=True) or {}
        mode = (body.get("mode") or "none").strip()
        valid = {"none", "tool_timeout", "db_error", "test_failure", "invalid_llm_json"}
        if mode not in valid:
            return jsonify({"error": f"mode must be one of {sorted(valid)}"}), 400
        registry.failure_mode = "none" if mode == "invalid_llm_json" else mode
        llm.simulate_invalid_json = mode == "invalid_llm_json"
        return jsonify({"failure_mode": mode})

    @app.post("/api/evals/run")
    def run_evals_endpoint():
        from evals.run_evals import run_all_evals

        report = run_all_evals()
        return jsonify(report)

    return app


if __name__ == "__main__":
    application = create_app()
    port = int(os.getenv("PORT", "5050"))
    debug = os.getenv("DEBUG", "false").lower() == "true"
    application.run(host="0.0.0.0", port=port, debug=debug, threaded=True)
