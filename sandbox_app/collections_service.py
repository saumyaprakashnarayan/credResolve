"""
sandbox_app/collections_service.py — Collection Dashboard Aggregation Service

WHAT:  Computes daily collection totals displayed on the Operations Dashboard.
WHY:   Contains an intentional seeded bug for Scenario 1 ("The collection
       dashboard is showing incorrect numbers"): `get_daily_collection_total`
       sums ALL rows in `payments` for a given date without filtering
       `status = 'SETTLED'` (or subtracting reversals), causing PENDING and
       FAILED UPI retry attempts to inflate dashboard metrics.
HOW:   The agent discovers this by querying `sandbox.db` read-only, comparing
       against `RULE-FIN-003`, reading this file, patching the SQL filter in an
       isolated sandbox branch, and verifying with `pytest`.
"""

from __future__ import annotations

import sqlite3
from typing import Any


def get_daily_collection_total(conn: sqlite3.Connection, target_date: str) -> dict[str, Any]:
    """Return dashboard collection summary for a given YYYY-MM-DD date."""
    # INTENTIONAL BUG (Scenario 1): Missing `AND status = 'SETTLED'` filter and
    # duplicate payment attempt handling; includes PENDING / FAILED retries.
    row = conn.execute(
        """
        SELECT COUNT(*) AS txn_count, COALESCE(SUM(amount), 0.0) AS total_amount
        FROM payments
        WHERE payment_date = ?
        """,
        (target_date,),
    ).fetchone()
    return {
        "date": target_date,
        "txn_count": int(row["txn_count"]),
        "total_amount": round(float(row["total_amount"]), 2),
    }


def get_settled_ledger_total(conn: sqlite3.Connection, target_date: str) -> dict[str, Any]:
    """Finance source-of-truth query adhering to RULE-FIN-003 (SETTLED only)."""
    row = conn.execute(
        """
        SELECT COUNT(DISTINCT payment_id) AS txn_count,
               COALESCE(SUM(amount), 0.0) AS total_amount
        FROM payments
        WHERE payment_date = ? AND status = 'SETTLED'
        """,
        (target_date,),
    ).fetchone()
    return {
        "date": target_date,
        "txn_count": int(row["txn_count"]),
        "total_amount": round(float(row["total_amount"]), 2),
    }
