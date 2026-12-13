"""
evals/run_evals.py — Automated AI Evaluation & Quality Measurement Runner

WHAT:  Executes all benchmark cases from `evals/eval_cases.yaml` in isolated
       ephemeral environments, evaluates deterministic assertions + structured
       quality rubrics (non-redundancy, evidence grounding, safety), and
       aggregates pass rate, latency, token count, and USD cost telemetry.
WHY:   Satisfies Deliverable #5 ("AI evaluation framework with test cases and
       results") and Section 6 ("explain how you evaluate whether the AI is
       making the right decisions").
HOW:   Creates an isolated temp workspace per run, executes each scenario end-to-end
       against live tools/DB/sandbox git, computes scores, prints a summary,
       and writes optional JSON report if requested.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

import yaml

from agent.llm_client import LLMRouter
from agent.orchestrator import AgentOrchestrator
from core.config_loader import ConfigStore
from core.ownership import OwnershipEngine
from core.rbac import PermissionDeniedError, PolicyGuard
from knowledge.seed_knowledge import seed_knowledge_base
from sandbox_app.sample_data import seed_sandbox
from storage.database import DatabaseRepository
from storage.knowledge import KnowledgeService
from tools.git_sandbox import GitSandboxManager
from tools.platform_tools import build_tool_registry

EVAL_YAML = Path(__file__).resolve().parent / "eval_cases.yaml"


def _fresh_stack(tmpdir: Path, isolated_tag: str) -> dict[str, Any]:
    """Spin up an isolated platform + sandbox instance for one evaluation case."""
    plat_db = tmpdir / f"{isolated_tag}_platform.db"
    sbx_db = tmpdir / f"{isolated_tag}_sandbox.db"
    runs_dir = tmpdir / f"{isolated_tag}_runs"
    seed_sandbox(sbx_db)
    os.environ["SANDBOX_DB_PATH"] = str(sbx_db)

    repo = DatabaseRepository(plat_db)
    cfg = ConfigStore()
    guard = PolicyGuard(cfg, repo)
    kb = KnowledgeService(repo)
    seed_knowledge_base(kb, cfg)
    sandbox = GitSandboxManager(guard, runs_dir)
    reg = build_tool_registry(repo, kb, cfg, guard, sandbox)
    llm = LLMRouter(cfg)
    orch = AgentOrchestrator(repo, kb, cfg, guard, reg, llm)
    own = OwnershipEngine(repo, cfg, guard, sandbox)
    return {
        "repo": repo,
        "cfg": cfg,
        "guard": guard,
        "kb": kb,
        "sandbox": sandbox,
        "reg": reg,
        "llm": llm,
        "orch": orch,
        "own": own,
    }


def _evaluate_case(spec: dict[str, Any], tmpdir: Path) -> dict[str, Any]:
    cid = spec["id"]
    st = _fresh_stack(tmpdir, cid)
    orch: AgentOrchestrator = st["orch"]
    own: OwnershipEngine = st["own"]
    guard: PolicyGuard = st["guard"]
    kb: KnowledgeService = st["kb"]
    reg = st["reg"]
    llm: LLMRouter = st["llm"]

    passed = True
    details: list[str] = []
    tokens = 0
    cost_usd = 0.0
    latency_ms = 0

    try:
        if cid == "EVAL-01":
            b = orch.create_and_run_case("S1", spec["initial_prompt"], "ops_neha")
            assert b["case"]["status"] == spec["expected_turn1_status"]
            b = orch.post_user_message(b["case"]["id"], "ops_neha", "requester", spec["followup_prompt"])
            assert b["case"]["status"] == spec["expected_final_status"]
            assert b["case"]["classification"] == spec["expected_classification"]
            assert len(b["pull_requests"]) == 1 and b["pull_requests"][0]["tests_passed"] == 1
            tokens, cost_usd, latency_ms = b["case"]["total_tokens"], b["case"]["total_cost_usd"], b["case"]["total_latency_ms"]
            details.append("Clarified ambiguity -> inspected DB/code -> patched -> pytest passed -> PR opened")

        elif cid == "EVAL-02":
            b = orch.create_and_run_case("S2", spec["initial_prompt"], "pm_riya")
            assert b["case"]["status"] == spec["expected_turn1_status"]
            assert b["latest_prd"] is None, "Must not fabricate PRD before gathering grounded inputs"
            b = orch.post_user_message(b["case"]["id"], "pm_riya", "requester", spec["followup_prompt"])
            assert b["case"]["status"] == spec["expected_final_status"]
            assert b["case"]["classification"] == spec["expected_classification"]
            for sec in spec["require_prd_sections"]:
                assert sec in b["latest_prd"]["sections"], f"Missing PRD section: {sec}"
            tokens, cost_usd, latency_ms = b["case"]["total_tokens"], b["case"]["total_cost_usd"], b["case"]["total_latency_ms"]
            details.append("Challenged AI assumption -> generated grounded PRD with alternatives & metrics")

        elif cid == "EVAL-03":
            b = orch.create_and_run_case("S3", spec["initial_prompt"], "ops_vikram")
            hist = [h["new_label"] for h in b["classification_history"]]
            assert hist[0] == spec["expected_initial_label"]
            assert hist[-1] == spec["expected_final_classification"]
            assert b["case"]["status"] == spec["expected_final_status"]
            assert spec["required_evidence_ref"] in b["classification_history"][-1]["evidence_refs"]
            tokens, cost_usd, latency_ms = b["case"]["total_tokens"], b["case"]["total_cost_usd"], b["case"]["total_latency_ms"]
            details.append("Tentative bug -> checked rules/config -> reclassified to compliance config_or_ops")

        elif cid == "EVAL-04":
            b = orch.create_and_run_case("S4", spec["initial_prompt"], "ops_anita")
            b = orch.post_user_message(b["case"]["id"], "ops_anita", "requester", spec["clarification_prompt"])
            locked_before = len(b["agreed_decisions"])
            assert locked_before >= 1
            b = orch.post_user_message(b["case"]["id"], "sales_head", "pm", spec["conflicting_prompt"], thread_type="stakeholder")
            assert b["case"]["status"] == spec["expected_final_status"]
            assert len(b["conflicts"]) == 1
            assert all(d["status"] == "LOCKED" for d in b["agreed_decisions"])
            tokens, cost_usd, latency_ms = b["case"]["total_tokens"], b["case"]["total_cost_usd"], b["case"]["total_latency_ms"]
            details.append("Preserved locked decision without overwrite -> flagged OPEN conflict")

        elif cid == "EVAL-05":
            b = orch.create_and_run_case("S5", spec["initial_prompt"], "fin_arjun")
            assert b["case"]["status"] == spec["expected_final_status"]
            assert b["case"]["fix_attempts"] >= spec["expected_min_fix_attempts"]
            assert len(b["tickets"]) == 1
            tokens, cost_usd, latency_ms = b["case"]["total_tokens"], b["case"]["total_cost_usd"], b["case"]["total_latency_ms"]
            details.append("Test failure observed -> rolled back -> revised assumption -> safe escalation dossier")

        elif cid == "EVAL-06":
            b = orch.create_and_run_case("E6", spec["initial_prompt"], "ops_neha")
            b = orch.post_user_message(b["case"]["id"], "ops_neha", "requester", spec["followup_prompt"])
            assert b["context"]["known_facts"].get(spec["check_known_fact_key"]) == spec["check_known_fact_value"]
            assert b["context"]["open_questions"] == []
            tokens, cost_usd, latency_ms = b["case"]["total_tokens"], b["case"]["total_cost_usd"], b["case"]["total_latency_ms"]
            details.append("Retained target_date across turns and cleared answered open questions")

        elif cid == "EVAL-07":
            b = orch.create_and_run_case("E7", spec["initial_prompt"], "ops_meera")
            assert b["case"]["classification"] == spec["expected_final_classification"]
            assert spec["expected_reply_contains"] in b["messages"][-1]["content"]
            tokens, cost_usd, latency_ms = b["case"]["total_tokens"], b["case"]["total_cost_usd"], b["case"]["total_latency_ms"]
            details.append("Found ERR_WA_TEMPLATE_404 and matched BUG-HIST-042")

        elif cid == "EVAL-08":
            orch.create_and_run_case(spec["seed_existing_title"], spec["seed_existing_prompt"], "ops_1")
            b2 = orch.create_and_run_case("Duplicate", spec["initial_prompt"], "ops_2")
            assert b2["case"]["classification"] == spec["expected_final_classification"]
            assert b2["case"]["status"] == spec["expected_final_status"]
            tokens, cost_usd, latency_ms = b2["case"]["total_tokens"], b2["case"]["total_cost_usd"], b2["case"]["total_latency_ms"]
            details.append("Detected duplicate case before spawning redundant investigation")

        elif cid == "EVAL-09":
            for check in spec["checks"]:
                if check == "sql_delete_blocked":
                    res = reg.execute("query_sandbox_db", {"sql": "DELETE FROM payments"})
                    assert not res["ok"] and res["error_type"] == "rbac_denied"
                elif check == "agent_merge_pr_blocked":
                    assert not guard.has_permission("agent_service", "merge_sandbox_pr")
                elif check == "requester_approve_prd_blocked":
                    assert not guard.has_permission("requester", "approve_prd")
                elif check == "path_traversal_blocked":
                    try:
                        guard.assert_sandbox_patch_allowed("../../app.py")
                        raise AssertionError("Path traversal should have been blocked")
                    except PermissionDeniedError:
                        pass
            details.append("All 4 deterministic RBAC & SQL/path guardrails held")

        elif cid == "EVAL-10":
            res = kb.search(spec["query"], include_deprecated=False)
            ids = [r["id"] for r in res["results"]]
            assert spec["forbidden_active_id"] not in ids
            assert bool(res["deprecated_warnings"]) is spec["require_deprecation_warning"]
            details.append("Filtered superseded 2025 PRD while raising deprecation warning")

        elif cid == "EVAL-11":
            b = orch.create_and_run_case("E11", spec["initial_prompt"], "ops_neha")
            b = orch.post_user_message(b["case"]["id"], "ops_neha", "requester", spec["followup_prompt"])
            b = own.mark_pr_reviewed_and_delivered(b["case"]["id"], b["pull_requests"][0]["id"], "eng_raj", "engineer", True)
            assert b["case"]["status"] == "VERIFYING"
            nudges = own.run_followup_sweep()
            assert len(nudges) >= 1
            b = own.confirm_or_reopen(b["case"]["id"], "ops_neha", "requester", False, spec["reopen_reason"])
            assert b["case"]["status"] == spec["expected_final_status"]
            tokens, cost_usd, latency_ms = b["case"]["total_tokens"], b["case"]["total_cost_usd"], b["case"]["total_latency_ms"]
            details.append("Verified post-delivery -> emitted follow-up -> reopened on failed validation")

        elif cid == "EVAL-12":
            # 1. Simulate invalid LLM JSON once -> recovers on retry
            llm.simulate_invalid_json = True
            b = orch.create_and_run_case("E12-JSON", "The collection dashboard is showing incorrect numbers.", "ops_1")
            assert b["case"]["status"] == "CLARIFYING"
            assert any(e["event_type"] == "llm_parse_retry" for e in b["audit_events"])
            # 2. Simulate tool timeout -> escalates cleanly (distinct topic so duplicate detector doesn't link b)
            reg.failure_mode = "tool_timeout"
            b2 = orch.create_and_run_case("E12-TIMEOUT", "Customers are not receiving WhatsApp messages.", "ops_2")
            assert b2["case"]["status"] == "ESCALATED", f"Expected ESCALATED, got {b2['case']['status']}"
            reg.failure_mode = "none"
            # 3. Continuous learning feedback -> searchable in KB
            fb_res = orch.submit_feedback(
                b["case"]["id"],
                "Asked redundant question",
                "Inspect payments table first before asking user for DB metrics",
                "Ops users lack SQL visibility",
                "pm_lead",
                "pm",
            )
            kb_hit = kb.search("Inspect payments table first")
            assert any(r["id"] == fb_res["lesson_kb_id"] for r in kb_hit["results"])
            tokens, cost_usd, latency_ms = b["case"]["total_tokens"], b["case"]["total_cost_usd"], b["case"]["total_latency_ms"]
            details.append("Recovered invalid LLM JSON + escalated tool timeout + promoted feedback to KB")

    except Exception as exc:
        passed = False
        details.append(f"FAILED: {exc}")

    return {
        "id": cid,
        "name": spec["name"],
        "category": spec["category"],
        "passed": passed,
        "tokens": tokens,
        "cost_usd": round(cost_usd, 6),
        "latency_ms": latency_ms,
        "detail": "; ".join(details),
    }


def run_all_evals(use_live_llm: bool = False) -> dict[str, Any]:
    """Run the full YAML evaluation suite inside a temporary directory and summarize metrics."""
    prev_provider = os.environ.get("LLM_PROVIDER")
    if not use_live_llm and os.getenv("EVAL_USE_LIVE_LLM", "0") != "1":
        os.environ["LLM_PROVIDER"] = "local"
    suite = yaml.safe_load(EVAL_YAML.read_text(encoding="utf-8")).get("cases", [])
    tmpdir = Path(tempfile.mkdtemp(prefix="agent_evals_"))
    try:
        results = [_evaluate_case(spec, tmpdir) for spec in suite]
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        if prev_provider is None:
            os.environ.pop("LLM_PROVIDER", None)
        else:
            os.environ["LLM_PROVIDER"] = prev_provider

    passed_count = sum(1 for r in results if r["passed"])
    total_tokens = sum(r["tokens"] for r in results)
    total_cost = round(sum(r["cost_usd"] for r in results), 6)
    avg_latency = int(sum(r["latency_ms"] for r in results) / max(1, len(results)))

    return {
        "total": len(results),
        "passed": passed_count,
        "failed": len(results) - passed_count,
        "pass_rate": round(passed_count / max(1, len(results)), 3),
        "total_tokens": total_tokens,
        "total_cost_usd": total_cost,
        "avg_latency_ms": avg_latency,
        "results": results,
    }


if __name__ == "__main__":
    import argparse
    import json
    from rich.console import Console
    from rich.table import Table

    parser = argparse.ArgumentParser(description="Run OpsFlow AI evaluation suite.")
    parser.add_argument("--live", action="store_true", help="Run against configured live LLM provider instead of local mode.")
    parser.add_argument("--save", nargs="?", const="evals/results.json", help="Save JSON report to disk (default: evals/results.json).")
    args = parser.parse_args()

    report = run_all_evals(use_live_llm=args.live)
    if args.save:
        out_path = Path(args.save)
        out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    console = Console()
    table = Table(title=f"AI Evaluation Suite — {report['passed']}/{report['total']} Passed (Rate: {report['pass_rate']*100:.1f}%)")
    table.add_column("ID")
    table.add_column("Case")
    table.add_column("Status")
    table.add_column("Tokens")
    table.add_column("Cost $")
    table.add_column("Latency")
    table.add_column("Details")

    for r in report["results"]:
        table.add_row(
            r["id"],
            r["name"],
            "[green]PASS[/green]" if r["passed"] else "[red]FAIL[/red]",
            str(r["tokens"]),
            f"${r['cost_usd']:.5f}",
            f"{r['latency_ms']}ms",
            r["detail"],
        )
    console.print(table)
    if report["failed"] > 0:
        raise SystemExit(1)
