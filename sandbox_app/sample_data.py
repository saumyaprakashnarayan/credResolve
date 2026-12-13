"""
sandbox_app/sample_data.py — Deterministic Sandbox Database & Log Seeder

WHAT:  Populates `data/sandbox.db` with realistic lending/collection tables
       (`payments`, `loans`, `call_logs`) and writes JSONL application logs to
       `sandbox_app/logs/app.log`.
WHY:   Gives the agent real data to inspect via `query_sandbox_db` and
       `query_logs` during bug investigation and compliance verification.
WHEN:  Called idempotently on platform startup and during eval setup.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_SANDBOX_DB = BASE_DIR / "data" / "sandbox.db"
DEFAULT_LOG_PATH = Path(__file__).resolve().parent / "logs" / "app.log"


def seed_sandbox(
    db_path: str | Path | None = None,
    log_path: str | Path | None = None,
) -> Path:
    """Create and seed the sandbox SQLite DB and structured JSONL logs."""
    resolved_db = Path(db_path or os.getenv("SANDBOX_DB_PATH", str(DEFAULT_SANDBOX_DB)))
    resolved_log = Path(log_path or DEFAULT_LOG_PATH)
    resolved_db.parent.mkdir(parents=True, exist_ok=True)
    resolved_log.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(resolved_db))
    try:
        conn.executescript(
            """
            DROP TABLE IF EXISTS payments;
            DROP TABLE IF EXISTS loans;
            DROP TABLE IF EXISTS call_logs;

            CREATE TABLE loans (
                loan_id TEXT PRIMARY KEY,
                customer_name TEXT NOT NULL,
                customer_phone TEXT NOT NULL,
                dpd_bucket TEXT NOT NULL,
                emi_due REAL NOT NULL,
                customer_timezone TEXT NOT NULL
            );

            CREATE TABLE payments (
                payment_id TEXT PRIMARY KEY,
                loan_id TEXT NOT NULL,
                customer_phone TEXT NOT NULL,
                amount REAL NOT NULL,
                mode TEXT NOT NULL,
                status TEXT NOT NULL, -- SETTLED | PENDING | FAILED | REVERSED
                payment_date TEXT NOT NULL
            );

            CREATE TABLE call_logs (
                call_id TEXT PRIMARY KEY,
                loan_id TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                attempted_local_hour INTEGER NOT NULL,
                outcome TEXT NOT NULL,
                reason TEXT NOT NULL,
                call_date TEXT NOT NULL
            );
            """
        )

        loans = [
            ("LN-1001", "Aarav Sharma", "9876501234", "30_DPD", 5000.0, "Asia/Kolkata"),
            ("LN-1002", "Priya Verma", "9811124567", "60_DPD", 8500.0, "Asia/Kolkata"),
            ("LN-1003", "Rohan Nair", "9900018899", "15_DPD", 3200.0, "Asia/Kolkata"),
        ]
        conn.executemany("INSERT INTO loans VALUES (?, ?, ?, ?, ?, ?)", loans)

        # Seeded payments for 2026-12-13:
        # Settled total = 5000.0 + 3200.0 = 8200.0 (2 settled payments)
        # Dashboard buggy query sums ALL rows = 5000 + 5000 (PENDING retry) + 8500 (FAILED) + 3200 = 21700.0!
        payments = [
            ("PAY-01", "LN-1001", "9876501234", 5000.0, "UPI", "SETTLED", "2026-12-13"),
            ("PAY-02", "LN-1001", "9876501234", 5000.0, "UPI", "PENDING", "2026-12-13"),
            ("PAY-03", "LN-1002", "9811124567", 8500.0, "NACH", "FAILED", "2026-12-13"),
            ("PAY-04", "LN-1003", "9900018899", 3200.0, "UPI", "SETTLED", "2026-12-13"),
            ("PAY-05", "LN-1002", "9811124567", 4000.0, "UPI", "SETTLED", "2026-12-12"),
            ("PAY-06", "LN-1002", "9811124567", 500.0, "UPI", "REVERSED", "2026-12-12"),
        ]
        conn.executemany("INSERT INTO payments VALUES (?, ?, ?, ?, ?, ?, ?)", payments)

        call_logs = [
            (
                "CALL-901",
                "LN-1001",
                "agent_riya",
                16,
                "CONNECTED",
                "Customer promised payment by evening",
                "2026-12-13",
            ),
            (
                "CALL-902",
                "LN-1002",
                "agent_riya",
                19,
                "BLOCKED",
                "Blocked by compliance policy RULE-COMP-001: outbound customer calls allowed only between 08:00 and 19:00 local time.",
                "2026-12-13",
            ),
            (
                "CALL-903",
                "LN-1003",
                "agent_kabir",
                20,
                "BLOCKED",
                "Blocked by compliance policy RULE-COMP-001: outbound customer calls allowed only between 08:00 and 19:00 local time.",
                "2026-12-13",
            ),
        ]
        conn.executemany("INSERT INTO call_logs VALUES (?, ?, ?, ?, ?, ?, ?)", call_logs)
        conn.commit()
    finally:
        conn.close()

    log_entries = [
        {
            "ts": "2026-12-13T09:15:10Z",
            "level": "WARN",
            "service": "collections",
            "event": "ledger_reconciliation_mismatch",
            "date": "2026-12-13",
            "dashboard_total": 21700.0,
            "settled_ledger_total": 8200.0,
            "delta": 13500.0,
            "message": "Dashboard summary (21700.0) diverges from finance settled ledger (8200.0) on 2026-12-13; PENDING/FAILED rows present in payments.",
        },
        {
            "ts": "2026-12-13T10:02:44Z",
            "level": "ERROR",
            "service": "whatsapp",
            "event": "template_dispatch_failed",
            "error_code": "ERR_WA_TEMPLATE_404",
            "template_requested": "payment_reminder_v3",
            "approved_default": "payment_reminder_v2",
            "message": "Meta gateway rejected template 'payment_reminder_v3' (not approved).",
        },
        {
            "ts": "2026-12-13T13:31:00Z",
            "level": "INFO",
            "service": "dialer",
            "event": "outbound_call_blocked",
            "rule_id": "RULE-COMP-001",
            "customer_local_hour": 19,
            "message": "Outbound call blocked at 19:05 IST per RULE-COMP-001 (08:00-19:00 calling window).",
        },
        {
            "ts": "2026-12-13T14:05:12Z",
            "level": "WARN",
            "service": "dialer",
            "event": "latency_spike",
            "p95_ms": 2840,
            "message": "WebRTC signaling handshake p95 latency elevated during shift change.",
        },
        {
            "ts": "2026-12-13T14:20:00Z",
            "level": "ERROR",
            "service": "reconciliation",
            "event": "net_recovery_discrepancy",
            "message": "Net recovery calculation overstates totals when REVERSED or PENDING records exist.",
        },
    ]
    resolved_log.write_text("\n".join(json.dumps(e) for e in log_entries) + "\n", encoding="utf-8")
    return resolved_db


if __name__ == "__main__":
    path = seed_sandbox()
    print(f"Seeded sandbox DB at {path}")
