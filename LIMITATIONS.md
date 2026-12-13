# Known Limitations & Unresolved Problems

1. **Offline Local Reasoning Engine vs Live LLM Reasoning:**
   - When no `OPENAI_API_KEY`, `GEMINI_API_KEY` (`GOOGLE_API_KEY`), or `ANTHROPIC_API_KEY` is configured, `LLMRouter` falls back to `LocalReasoningEngine`. While it executes real tools against live DB/logs/code/Git/`pytest`, its natural-language parsing uses domain heuristics; novel phrasings outside seeded domains work best with a live LLM key in `.env`.
2. **Process-Level Sandbox Isolation:**
   - `GitSandboxManager` isolates patches inside `.sandbox_runs/<case_id>/` and validates paths against `allowed_patch_prefixes` with a 20s subprocess timeout, rather than spinning up kernel-isolated containers (Docker/gVisor/Firecracker) per untrusted test execution.
3. **Single-Worker WSGI Concurrency (`-w 1 --threads 4`):**
   - Production container configs (`Dockerfile`, `Procfile`) run one Gunicorn process with 4 threads so SQLite WAL writes stay contention-free and runtime toggles (`ToolRegistry.failure_mode`, `_gemini_model_fallback`) remain shared in memory. Horizontal scaling across multiple pods requires migrating persistence to PostgreSQL and shared state to Redis.
4. **Simulated Pull Requests & Engineering Ticketing:**
   - Pull requests (`pull_requests` table with real `git diff` and `pytest` output) and tickets (`tickets` table) are persisted locally rather than calling live GitHub/Linear/Jira APIs. Integrating external providers requires implementing API adapters behind `tools/platform_tools.py`.
5. **Synchronous Turn Execution & On-Demand Follow-up Sweeps:**
   - Agent reasoning turns execute synchronously inside HTTP requests, and `OwnershipEngine.run_followup_sweep()` runs via API/UI trigger rather than a background cron/queue worker (Celery/Temporal).
6. **Demo Role Switcher Trust Boundary:**
   - The Admin & Demo Tools bar lets evaluators switch roles (`requester`, `pm`, `engineer`, `compliance_admin`) in-browser without login tokens to verify RBAC enforcement. Multi-user production deployment requires replacing request-body role claims with signed JWT/SSO session middleware.
7. **Lexical/TF-IDF Semantic Retrieval Ceiling:**
   - Hybrid SQLite FTS5 + `scikit-learn` TF-IDF excels at exact error codes (`ERR_WA_TEMPLATE_404`, `RULE-COMP-001`) offline, but pure paraphrase queries without overlapping terms would benefit from dense neural embeddings (`pgvector`).
8. **Demo Video Not Included:**
   - A recorded walkthrough video is not generated in the repository; live evaluation can run directly via `python3 app.py` or `docker compose up --build`.
