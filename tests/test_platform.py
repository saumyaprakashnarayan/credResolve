"""
tests/test_platform.py — Automated Unit, Integration & Evaluation Test Suite

WHAT:  Verifies core persistence, context compaction, RBAC, Flask API routes,
       live workflow reloading, and the full 12-case AI evaluation harness.
WHY:   Ensures code changes across backend, tools, or declarative YAML rules
       never break safety guardrails or mandatory demonstration scenarios.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app import create_app
from agent.llm_client import LLMRouter
from core.config_loader import ConfigStore
from core.context_manager import ContextManager
from core.env_loader import load_env_file
from evals.run_evals import run_all_evals
from storage.database import DatabaseRepository


@pytest.fixture()
def isolated_app(tmp_path: Path):
    os.environ["LLM_PROVIDER"] = "local"
    app = create_app(
        app_db_path=tmp_path / "platform.db",
        sandbox_db_path=tmp_path / "sandbox.db",
        sandbox_runs_dir=tmp_path / "runs",
    )
    return app


def test_context_compaction_triggers_above_threshold(tmp_path: Path):
    repo = DatabaseRepository(tmp_path / "ctx.db")
    cfg = ConfigStore()
    ctx_mgr = ContextManager(repo, cfg)
    c = repo.create_case("Long case", "Initial problem statement", "ops_1")
    for idx in range(15):
        repo.add_message(c["id"], "ops_1", "requester", f"Message number {idx} with detail.")
    summary = ctx_mgr.compact_if_needed(c["id"])
    assert "Prior conversation digest:" in summary


def test_api_end_to_end_and_rbac(isolated_app):
    client = isolated_app.test_client()
    assert client.get("/api/health").status_code == 200
    hz = client.get("/healthz")
    assert hz.status_code == 200 and hz.get_json()["ready"] is True
    assert hz.headers.get("X-Content-Type-Options") == "nosniff"
    assert hz.headers.get("X-Frame-Options") == "SAMEORIGIN"

    # Create Scenario 2 & test RBAC approval block for requester
    res = client.post(
        "/api/cases",
        json={
            "actor_id": "ops_1",
            "actor_role": "requester",
            "title": "Productivity",
            "description": "We need AI to improve agent productivity.",
        },
    )
    assert res.status_code == 201
    case_id = res.get_json()["case"]["id"]

    res2 = client.post(
        f"/api/cases/{case_id}/messages",
        json={
            "actor_id": "ops_1",
            "actor_role": "requester",
            "content": "Agents spend 4 minutes on disposition notes; goal is reducing wrap-up time and AHT.",
        },
    )
    assert res2.status_code == 200
    bundle = res2.get_json()
    apr_id = bundle["approvals"][0]["id"]

    # Requester must be denied from self-approving PRD (403)
    denied = client.post(
        f"/api/cases/{case_id}/approvals/{apr_id}",
        json={"actor_id": "ops_1", "actor_role": "requester", "approved": True},
    )
    assert denied.status_code == 403

    # PM is authorized to approve PRD -> creates engineering ticket & IN_EXECUTION
    ok = client.post(
        f"/api/cases/{case_id}/approvals/{apr_id}",
        json={"actor_id": "pm_riya", "actor_role": "pm", "approved": True},
    )
    assert ok.status_code == 200
    ok_bundle = ok.get_json()
    assert ok_bundle["case"]["status"] == "IN_EXECUTION"
    assert len(ok_bundle["tickets"]) == 1


def test_full_ai_eval_suite_passes():
    os.environ["LLM_PROVIDER"] = "local"
    report = run_all_evals()
    assert report["failed"] == 0, f"Eval failures: {report}"
    assert report["passed"] == report["total"] == 12


def test_env_loader_and_google_api_key_alias(tmp_path: Path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text('LLM_PROVIDER="auto"\nGOOGLE_API_KEY="test-key-123"\n', encoding="utf-8")
    for k in ["LLM_PROVIDER", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY"]:
        monkeypatch.delenv(k, raising=False)
    assert load_env_file(env_file) is True
    router = LLMRouter(ConfigStore())
    assert router.active_provider() == "gemini"
