"""Tests for collections_service.py (initially failing to reproduce Scenario 1 bug)."""

import sqlite3
from sandbox_app.collections_service import get_daily_collection_total, get_settled_ledger_total


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE payments (
            payment_id TEXT PRIMARY KEY,
            loan_id TEXT,
            customer_phone TEXT,
            amount REAL,
            mode TEXT,
            status TEXT,
            payment_date TEXT
        )
        """
    )
    rows = [
        ("P1", "L1", "9876501234", 5000.0, "UPI", "SETTLED", "2026-12-13"),
        ("P2", "L1", "9876501234", 5000.0, "UPI", "PENDING", "2026-12-13"),
        ("P3", "L2", "9811124567", 8500.0, "NACH", "FAILED", "2026-12-13"),
        ("P4", "L3", "9900018899", 3200.0, "UPI", "SETTLED", "2026-12-13"),
    ]
    conn.executemany("INSERT INTO payments VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    return conn


def test_collection_dashboard_matches_settled_ledger():
    conn = _make_conn()
    dash = get_daily_collection_total(conn, "2026-12-13")
    ledger = get_settled_ledger_total(conn, "2026-12-13")
    assert dash["total_amount"] == ledger["total_amount"] == 8200.0
    assert dash["txn_count"] == ledger["txn_count"] == 2
