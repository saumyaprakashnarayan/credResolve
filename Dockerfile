# ==============================================================================
# Dockerfile — Single-Container Deployable Application Image
# ==============================================================================
# WHAT:  Packages the Flask control plane, Web UI, SQLite state engine,
#        isolated sandbox app, git CLI, and pytest eval harness.
# WHY:   Satisfies Deliverable #1 ("A working, deployable application") with
#        reproducible system binaries (git + python 3.12) needed for sandbox PRs.
# TRADEOFF:
#   - Single container keeps local deployment simple (`docker compose up`),
#     whereas production would separate the untrusted patch/test runner into
#     ephemeral gVisor/Firecracker or Docker-in-Docker worker containers.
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

RUN git config --global user.name "Sandbox Engineering Bot" \
    && git config --global user.email "agent-sandbox@local.dev"

EXPOSE 5050

ENV PYTHONUNBUFFERED=1
ENV PORT=5050

CMD ["python", "app.py"]
