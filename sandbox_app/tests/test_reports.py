"""Tests for reports_service.py PII masking policy."""

import sqlite3
from sandbox_app.reports_service import export_daily_report


def test_export_masks_phone_for_ops_agent():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE payments (payment_id TEXT, loan_id TEXT, customer_phone TEXT, amount REAL, status TEXT, payment_date TEXT)"
    )
    conn.execute(
        "INSERT INTO payments VALUES ('P1', 'L1', '9876501234', 5000.0, 'SETTLED', '2026-12-13')"
    )
    rows = export_daily_report(conn, "2026-12-13", requester_role="ops_agent", mask_pii=False)
    assert len(rows) == 1
    assert rows[0]["customer_phone"] == "******1234"
