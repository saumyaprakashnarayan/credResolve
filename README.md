# OpsFlow Agent — Autonomous Product & Engineering Control Plane

An AI-powered operational triage, root-cause debugging, and product specification platform built with Python, Flask, SQLite (WAL + FTS5), isolated Git sandboxes, and a single-page operational console.

Users submit requests in natural language across multiple conversation threads (`requester`, `stakeholder`, `engineering`). The platform gathers missing context without rigid questionnaires, investigates live logs/databases/code/policies, applies and tests code patches inside isolated Git branches before opening human-reviewed Pull Requests, drafts versioned PRDs with locked decision tracking and conflict detection, enforces role-based access control in deterministic Python, and follows cases through post-delivery verification.

---

## What Was Built

### 1. Stateful Agent Control Plane (`agent/`, `core/`)
- **Dynamic Orchestrator (`agent/orchestrator.py`):** Runs a bounded Reason → Tool Call → Observe loop (`max_agent_steps_per_turn: 14`, `case_token_budget: 60000`) driven by declarative state transition rules in `config/workflows.yaml`. Handles JSON parse retries, tool error escalation, and full audit logging.
- **Multi-Provider LLM Router & Offline Engine (`agent/llm_client.py`):**
  - Supports **OpenAI**, **Gemini**, and **Anthropic** over `httpx` REST, routing initial triage/screening to a `fast` tier and investigation/patching/PRD reasoning to a `reasoning` tier with per-step token, USD cost, and latency accounting.
  - Includes a tool-driven `LocalReasoningEngine` fallback (`LLM_PROVIDER=local` or `auto` with no API keys) that runs the same multi-step tool loop against live SQLite data, logs, configs, source code, and `pytest`.
- **Multi-Thread Context & Compaction (`core/context_manager.py`):** Tracks structured `known_facts`, `assumptions_challenged`, `open_questions`, and `hypotheses` per case so answered facts are not re-asked, and compacts older turns into `conversation_summary` once thread length exceeds 12 messages.
- **Deterministic RBAC & Safety Guardrails (`core/rbac.py`, `config/policies.yaml`):** Enforces permissions across `requester`, `pm`, `engineer`, `compliance_admin`, and `agent_service` in Python code—blocking unauthorized approvals, workflow edits, direct production writes, non-`SELECT`/`WITH` SQL, and patches outside `allowed_patch_prefixes`.
- **Ownership & Delivery Verification (`core/ownership.py`):** Scans active cases for pending approvals, PR reviews, clarifications, and blockers via `run_followup_sweep()`, validates merged PR fixes against sandbox tests in `VERIFYING`, and automatically increments `reopen_count` and transitions to `REOPENED` when post-delivery validation fails.

### 2. Persistence, Tiered Knowledge & Conflict Governance (`storage/`, `knowledge/`)
- **SQLite WAL + FTS5 Schema (`storage/schema.sql`, `storage/database.py`):** Stores `cases`, `case_context`, `conversations`, `messages`, append-only `case_changes` (every status, context, classification, code patch/rollback, PR, PRD, decision, conflict, approval, ticket, and validation mutation with before/after values), append-only `classification_history`, immutable `prd_versions`, `agreed_decisions`, `conflicts`, `pull_requests`, `tickets`, `approvals`, `ai_feedback`, `followup_nudges`, and `audit_events`.
- **No Silent Overwrites on Requirements:** Confirmed decisions are written to `agreed_decisions` with `status = 'LOCKED'`. Contradictory stakeholder inputs or policy violations trigger `detect_and_record_conflict`, pausing execution in `BLOCKED_ON_CONFLICT` until an authorized `pm` or `compliance_admin` resolves it (marking any overridden decision `SUPERSEDED`, never erasing history).
- **Tiered Hybrid Retrieval (`storage/knowledge.py`, `knowledge/seed_knowledge.py`):** Combines SQLite FTS5 BM25, `scikit-learn` TF-IDF cosine similarity, and authority tiers (`1` = business/compliance rules, `2` = product docs & feedback lessons, `3` = resolved bugs, `4` = historical PRDs). Filters out `deprecated`/`superseded` specs by default while surfacing explicit deprecation warnings, and detects duplicate incoming cases via TF-IDF similarity.

### 3. Scoped Tools & Isolated Git Sandbox (`tools/`, `sandbox_app/`)
- **Typed Tool Registry (`tools/registry.py`, `tools/platform_tools.py`, `agent/orchestrator.py`):** Exposes 19 schema-validated tools (via `jsonschema`), including read-only DB inspection (`?mode=ro`), JSONL log querying, code search/read, config inspection, knowledge/duplicate lookup, classification updates, PRD drafting, decision locking, conflict recording, isolated patching, PR creation, ticket creation, and escalation.
- **Per-Case Git Workspaces (`tools/git_sandbox.py`):** Copies `sandbox_app/` into `.sandbox_runs/<case_id>/`, initializes an isolated `fix/<case_id>` branch, applies scoped patches, captures real `git diff` output, runs `pytest` against the isolated copy, and rolls back (`git checkout -- .`) on failed verification.
- **Target Operations Sandbox (`sandbox_app/`):** A seeded lending/collections application containing `collections_service.py`, `dialer_service.py`, `whatsapp_service.py`, `reports_service.py`, `reconciliation_service.py`, JSON configs, seeded SQLite data (`sample_data.py`), JSONL logs, and `pytest` suites demonstrating real SQL bugs, compliance window checks (`RULE-COMP-001`), PII masking (`RULE-COMP-002`), and multi-case reversal test failures.

### 4. Control Plane API & Operational Web Console (`app.py`, `web/`)
- **Flask REST API (`app.py`, `wsgi.py`):** Serves endpoints for case lifecycle, multi-thread messaging, conflict resolution, PRD approvals, PR reviews, ticket completion, delivery confirmation/reopening, human feedback submission, follow-up sweeps, knowledge search, live `workflows.yaml` viewing/updating, failure injection toggling, evaluation execution, and `/healthz` readiness checks. Wraps responses with `ProxyFix`, security headers, and configurable CORS (`CORS_ALLOW_ORIGIN`).
- **Progressive-Disclosure Web Console (`web/`):** Zero-build HTML/CSS/ES6 UI designed for clarity:
  - **Simple User View (default):** Focused *"What concern or request can we help you with?"* composer, starter tags, clickable sample cases, visual 5-step progress stepper (`Received` → `Clarify & Check` → `Fix or Plan` → `Review & Verify` → `Closed`), plain-English next-action banner, a user-visible **Change History** timeline (`Before → After` diffs and sandbox code patches), quick-reply suggestions, inline fixed/reopen confirmation, and Light/Dark theme toggle.
  - **Admin & Demo Tools (`Admin & Demo Tools: On`):** Reveals role & user switching, fault simulation (`test_failure`, `tool_timeout`, `db_error`, `invalid_llm_json`), follow-up sweeps, live eval runner, Audit & Reclassification trace table, and live `workflows.yaml` editor.
  - **Flexible Serving:** Uses relative static asset paths (`../static/`) and `detectApiBase()` auto-discovery so the page renders cleanly whether served by Flask (`http://127.0.0.1:5050`), VS Code Live Server, or `file://` (with an offline connection banner when the API server is stopped).

---

## Architecture & Tech Stack Trade-offs

| Layer | Implementation | Trade-offs Chosen |
| :--- | :--- | :--- |
| **Web & API** | Python 3.12 + Flask 3.0 (`app.py`) | Minimal dependency footprint, straightforward synchronous SQLite access, and rapid live inspection vs FastAPI's built-in OpenAPI/async ASGI. |
| **Orchestration** | Custom ~400-LOC state-aware loop + `config/workflows.yaml` | Complete visibility into step budgets, retries, and RBAC gates with instant YAML reload vs multi-agent frameworks (LangGraph/CrewAI) that obscure control flow. |
| **LLM Integration** | Direct `httpx` REST (OpenAI/Gemini/Anthropic) + `LocalReasoningEngine` | Zero vendor SDK lock-in, model-tier cost routing, and full offline execution against live tools vs coupling to provider SDKs. |
| **Storage & Search** | SQLite WAL + FTS5 BM25 + `scikit-learn` TF-IDF | Zero external database daemon, single-file ACID persistence, and exact error-code matching vs horizontal multi-writer scaling and dense neural embeddings (PostgreSQL + pgvector). |
| **Patch Isolation** | Per-case Git branches in `.sandbox_runs/` + subprocess `pytest` | ~150ms isolation with real diffs and rollback vs container-per-run overhead (Docker/gVisor), suitable for local sandbox execution. |
| **Frontend** | Zero-build HTML/CSS/ES6 served by Flask (`web/`) | Single-origin startup on port `5050` with no Node build pipeline vs component-level state scaling in React/Next.js. |

---

## Documentation & Artifacts

- **Architecture & Design:** [ARCHITECTURE.md](ARCHITECTURE.md)
- **Decision Log & Trade-offs:** [DECISION_LOG.md](DECISION_LOG.md)
- **Known Limitations:** [LIMITATIONS.md](LIMITATIONS.md)
- **Saved AI Evaluation Results:** [evals/results.json](evals/results.json)

---

## Repository Structure

```text
.
├── app.py                     # Flask application factory and REST API
├── wsgi.py                    # Production Gunicorn WSGI entrypoint
├── agent/
│   ├── llm_client.py          # Multi-provider LLM router, cost calculator, LocalReasoningEngine
│   └── orchestrator.py        # Bounded agent loop, state transitions, approvals, feedback
├── config/
│   ├── business_rules.yaml    # Authoritative compliance, finance, and ops rules
│   ├── policies.yaml          # RBAC permissions, SQL/path guardrails, model tier pricing
│   └── workflows.yaml         # Declarative state machine, budgets, and SLA hours
├── core/
│   ├── config_loader.py       # mtime-aware YAML reloader and transition validator
│   ├── context_manager.py     # Fact extraction, open-question clearing, message compaction
│   ├── env_loader.py          # Zero-dependency .env loader (setdefault semantics)
│   ├── ownership.py           # Follow-up sweep, PR verification, confirm/reopen lifecycle
│   └── rbac.py                # Deterministic permission and SQL/path enforcement
├── evals/
│   ├── eval_cases.yaml        # 12 automated benchmark & adversarial test specifications
│   ├── results.json           # Saved benchmark run output (12/12 passing)
│   └── run_evals.py           # Isolated eval runner (--save / --live) with cost/latency metrics
├── knowledge/
│   └── seed_knowledge.py      # Initial tiered rules, docs, resolved bugs, stale PRD, feedback
├── sandbox_app/               # Seeded operations sandbox (collections, dialer, whatsapp, reports, reconciliation)
├── storage/
│   ├── database.py            # Thread-safe SQLite repository and audit event store
│   ├── knowledge.py           # Hybrid FTS5 + TF-IDF search, deprecation warnings, duplicate matching
│   └── schema.sql             # Relational + FTS5 schema
├── tests/
│   └── test_platform.py       # Unit, API/RBAC integration, and eval harness pytest suite
├── tools/
│   ├── git_sandbox.py         # Isolated workspace setup, git diff, pytest runner, rollback
│   ├── platform_tools.py      # 18 registered investigation, engineering, and PM tools (plus decision locking in orchestrator.py)
│   └── registry.py            # JSON-schema validation, RBAC gating, failure injection, audit logging
├── web/                       # Progressive-disclosure UI (templates/index.html, static/app.js, static/styles.css)
├── .dockerignore
├── Dockerfile
├── docker-compose.yml
├── Procfile
├── render.yaml
├── pyproject.toml
└── requirements.txt
```

---

## Setup & Running Locally

### Local Python
```bash
# 1. Install dependencies (Python 3.11+)
pip install -r requirements.txt

# 2. Optional: configure live LLM API keys (defaults to offline LocalReasoningEngine if unset)
cp .env.example .env

# 3. Start the server (http://localhost:5050)
python3 app.py
```

### Docker (Production Container with Gunicorn)
```bash
docker compose up --build
```

### Cloud / PaaS Deployment (Render, Railway, Cloud Run, VPS)
- **WSGI Entrypoint:** `wsgi.py` (`gunicorn -w 1 --threads 4 -b 0.0.0.0:${PORT:-5050} --timeout 120 wsgi:app`)
- **Blueprints Included:** `Dockerfile`, `docker-compose.yml`, `.dockerignore`, `Procfile`, and `render.yaml`
- **Health / Readiness Check:** `GET /healthz` (verifies SQLite connectivity) and `GET /api/health`
- **Note on Workers:** Uses 1 Gunicorn worker with 4 threads (`-w 1 --threads 4`) so SQLite WAL writes and in-memory fault simulation / fallback caches stay consistent across requests.

### Environment Variables (`.env.example`)
- `LLM_PROVIDER`: `auto` | `local` | `openai` | `gemini` | `anthropic`
- `OPENAI_API_KEY`, `GEMINI_API_KEY` (or `GOOGLE_API_KEY` alias), `ANTHROPIC_API_KEY` (plus optional `*_FAST_MODEL` / `*_REASONING_MODEL` overrides)
- `APP_DB_PATH` (default `data/platform.db`), `SANDBOX_DB_PATH` (default `data/sandbox.db`), `SANDBOX_RUNS_DIR` (default `.sandbox_runs`)
- `CORS_ALLOW_ORIGIN` (default `*` for local static/Live-Server previews; set an explicit origin in production)
- `PORT` (default `5050`), `DEBUG` (default `false`)

---

## Verification & Evaluation

```bash
# Run the 12-case automated evaluation suite (offline deterministic mode; --save writes evals/results.json)
python3 -m evals.run_evals --save

# Run the evaluation suite against the live LLM configured in .env
python3 -m evals.run_evals --live

# Run platform unit, RBAC/API integration, and full eval tests
pytest -v

# Run standalone sandbox service tests
pytest sandbox_app/tests/test_dialer.py sandbox_app/tests/test_reports.py -v
```

For full interactive verification, start `python3 app.py`, open `http://127.0.0.1:5050`, check the top-bar provider badge (`AI: gemini` or `Offline Engine`), test the sample concerns, and toggle **Admin & Demo Tools** to switch roles, simulate faults, inspect audit traces, and run evaluations directly in the browser.

### Key API Endpoints
- `POST /api/cases` — Submit a new request and run initial triage/investigation
- `GET /api/cases/<case_id>/changes` — Retrieve the chronological change history (`case_changes`) performed on a concern
- `POST /api/cases/<case_id>/messages` — Post follow-up or multi-stakeholder messages (`requester`, `stakeholder`, `engineering`)
- `POST /api/cases/<case_id>/conflicts/<conflict_id>/resolve` — Resolve open requirement conflicts (`pm` / `compliance_admin`)
- `POST /api/cases/<case_id>/approvals/<approval_id>` — Approve/reject PRDs (`pm` / `compliance_admin`)
- `POST /api/cases/<case_id>/prs/<pr_id>/review` — Review/merge sandbox PR (`engineer`)
- `POST /api/cases/<case_id>/validate` — Confirm delivery (`CLOSED`) or reopen (`REOPENED`)
- `POST /api/cases/<case_id>/feedback` — Record incorrect AI actions into continuous-learning KB
- `POST /api/followups/sweep` — Trigger ownership nudges across waiting/blocked cases
- `GET|PUT /api/config/workflows` — Inspect or live-update `config/workflows.yaml` (`compliance_admin`)
- `POST /api/failure-injection` — Toggle `none | test_failure | tool_timeout | db_error | invalid_llm_json`
- `POST /api/evals/run` — Execute `evals/run_evals.py` over HTTP
