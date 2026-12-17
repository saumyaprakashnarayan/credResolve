# Architecture & Design Documentation

## 1. System Overview

```
+-------------------------------------------------------------------------+
|               Web Console (web/templates/index.html, app.js)            |
|  Simple View: Concern Composer · 5-Step Progress Tracker · Verification |
|  Admin/Demo View: Role Switcher · Fault Sim · Audit Trace · Evals/YAML  |
+------------------------------------+------------------------------------+
                                     | REST JSON + Security Headers
+------------------------------------v------------------------------------+
|           Control Plane (app.py + wsgi.py / Gunicorn -w 1 --threads 4)  |
|  ProxyFix · /healthz Readiness · Global Error Handlers · RBAC Gates     |
+--------+-------------------------+--------------------------+-----------+
         |                         |                          |
         v                         v                          v
+------------------+   +-----------------------+   +----------------------+
| Agent            |   | Ownership & Follow-up |   | PolicyGuard (RBAC)   |
| Orchestrator     |   | Engine                |   | config/policies.yaml |
| (workflows.yaml) |   | (core/ownership.py)   |   | Deterministic Code   |
+---+----------+---+   +-----------+-----------+   +----------+-----------+
    |          |                   |                          |
    v          v                   v                          |
+---------+ +-------------------------------------------------+-----------+
| LLM     | | Typed Tool Registry (tools/registry.py, platform_tools.py)  |
| Router  | | - Knowledge & Rules (FTS5 + TF-IDF + Authority Tiers 1-4)   |
| fast /  | | - Read-Only DB (?mode=ro) / Logs / Code / Config Inspection |
| reason  | | - Git Sandbox Workspaces (.sandbox_runs/<case_id> + pytest) |
+---------+ +-------------------------------------------------------------+
    |                              |
    v                              v
+-------------------------------------------------------------------------+
| Persistent Memory & State (SQLite WAL + FTS5 - storage/schema.sql)      |
| cases · case_context · case_changes · conversations · messages            |
| classification_history · prd_versions · agreed_decisions · conflicts      |
| pull_requests · tickets · approvals · knowledge_items · audit_events      |
+-------------------------------------------------------------------------+
```

## 2. Core Component Responsibilities

- **Control Plane (`app.py`, `wsgi.py`, `core/env_loader.py`):** Loads `.env` at startup (`setdefault` semantics preserving explicit environment overrides), wraps Flask with `ProxyFix` and security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`), exposes `/healthz` for container readiness checks, and serves the single-origin UI and REST API.
- **Dynamic Reasoning Loop (`agent/orchestrator.py`, `agent/llm_client.py`):**
  - Runs a bounded `Reason -> Tool Call -> Observe` loop up to `max_agent_steps_per_turn: 14` and `case_token_budget: 60000`.
  - **Model Routing:** Uses `fast` tier on step 0 and `reasoning` tier for deeper diagnosis/PRD reasoning. Tracks tokens, estimated USD cost (from `config/policies.yaml`), and latency per step.
  - **Provider Resilience:** Supports OpenAI, Gemini (`x-goog-api-key` header + cached automatic `404`/`429` model fallback), Anthropic, and a tool-driven `LocalReasoningEngine` for deterministic offline execution. Recovers from malformed LLM JSON via bounded retries.
- **Context & Multi-Thread Memory (`core/context_manager.py`):** Maintains structured `known_facts`, `assumptions_challenged`, `open_questions`, and `hypotheses` per case across separate `requester`, `stakeholder`, and `engineering` threads, compacting older messages into `conversation_summary` once thread length exceeds 12 messages.
- **Declarative State Machine (`config/workflows.yaml`, `core/config_loader.py`):** Loads YAML via file `mtime` checks so workflow rules reload dynamically without restarts. Transitions are validated before persistence (`INTAKE`, `CLARIFYING`, `INVESTIGATING`, `SPECIFYING`, `BLOCKED_ON_CONFLICT`, `AWAITING_REVIEW`, `AWAITING_APPROVAL`, `IN_EXECUTION`, `VERIFYING`, `REOPENED`, `DUPLICATE_LINKED`, `ESCALATED`, `CLOSED`).
- **Deterministic RBAC & Safety (`core/rbac.py`, `config/policies.yaml`):** Enforces role permissions (`requester`, `pm`, `engineer`, `compliance_admin`, `agent_service`) in Python code, opens `sandbox.db` read-only (`?mode=ro` + single-statement `SELECT`/`WITH` validation), bans direct production writes, and restricts patches to `allowed_patch_prefixes`.
- **Isolated Bug Patching (`tools/git_sandbox.py`, `sandbox_app/`):** Copies `sandbox_app/` per case into `.sandbox_runs/<case_id>/`, creates branch `fix/<case_id>`, applies scoped patches, captures `git diff`, runs `pytest`, opens PRs in `AWAITING_REVIEW`, and rolls back (`git checkout -- .`) + escalates with full diagnostic dossiers when tests fail.
- **Requirement Governance & Conflict Protection (`storage/database.py`):** Stores immutable `prd_versions` and `agreed_decisions` (`LOCKED` / `SUPERSEDED`). Incoming contradictory stakeholder or compliance claims call `detect_and_record_conflict`, pausing execution in `BLOCKED_ON_CONFLICT` without overwriting agreed decisions.
- **Tiered Knowledge & Continuous Learning (`storage/knowledge.py`, `knowledge/seed_knowledge.py`):** Hybrid FTS5 BM25 + `scikit-learn` TF-IDF search weighted by authority tier (`1` = business rules, `2` = product docs & promoted human feedback lessons, `3` = resolved bugs, `4` = historical PRDs). Excludes `deprecated`/`superseded` specs by default while emitting warnings, and screens incoming requests for duplicates.
- **Ownership & Validation (`core/ownership.py`):** Sweeps active work for stalled approvals, missing replies, and blocked tickets; runs sandbox tests after PR merges; and moves failed requester validations to `REOPENED`.
- **Frontend & Preview Delivery (`web/`, `app.py`):** Uses relative asset URLs (`../static/`) with an inline `.hidden` guard so static/Live-Server previews render cleanly alongside Flask serving, auto-discovers the API base URL (`detectApiBase()`) across same-origin and `:5050` with CORS headers (`CORS_ALLOW_ORIGIN`), and exposes an offline recovery banner when the backend is stopped.
- **Evaluation & Observability (`evals/run_evals.py`, `evals/results.json`):** Benchmarks 12 golden and adversarial cases in isolated temp workspaces (`--save` persists JSON metrics, `--live` targets the configured LLM provider), while every turn logs tool calls, model tiers, latency, token counts, and USD cost to `audit_events`.
