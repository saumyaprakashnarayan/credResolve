# ==============================================================================
# Dockerfile — Production-Ready Container Image
# ==============================================================================
# WHAT:  Packages the Flask control plane behind Gunicorn, the Web Console,
#        SQLite persistence, isolated sandbox app, git CLI, and pytest runner.
# WHY:   Runs as a non-root user with health checks, dynamic `$PORT` binding
#        (Render/Cloud Run/Railway compatible), and Gunicorn threaded worker.
# TRADEOFF:
#   - Gunicorn uses `-w 1 --threads 4`: single worker process avoids SQLite write
#     contention and keeps runtime failure-injection / fallback-model caches
#     consistent across threads. Horizontal multi-worker pods would move state
#     to PostgreSQL + Redis.
# ==============================================================================

FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    sqlite3 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN useradd --create-home --shell /bin/bash appuser \
    && mkdir -p /app/data /app/.sandbox_runs /app/sandbox_app/logs \
    && chown -R appuser:appuser /app

USER appuser

RUN git config --global user.name "Sandbox Engineering Bot" \
    && git config --global user.email "agent-sandbox@local.dev"

EXPOSE 5050

ENV PYTHONUNBUFFERED=1
ENV PORT=5050

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python3 -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.getenv(\"PORT\", \"5050\")}/healthz', timeout=3)"

CMD ["sh", "-c", "gunicorn -w 1 --threads 4 -b 0.0.0.0:${PORT:-5050} --timeout 120 --access-logfile - wsgi:app"]
