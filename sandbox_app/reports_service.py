"""
sandbox_app/reports_service.py — Collection Report Export Service

WHAT:  Exports daily payment reports in structured CSV rows with PII masking.
WHY:   1. Lets the AI Product Manager discover EXISTING report-download
          capabilities before falsely treating "download reports" as greenfield.
       2. Grounds Scenario 4 (Stakeholder PII conflict) against RULE-COMP-002.
"""

from __future__ import annotations

import sqlite3
from typing import Any


def mask_phone(phone: str) -> str:
    """Mask all but the last 4 digits of a phone number per RULE-COMP-002."""
    if len(phone) <= 4:
        return "****"
    return "*" * (len(phone) - 4) + phone[-4:]


def export_daily_report(
    conn: sqlite3.Connection, target_date: str, requester_role: str = "ops_agent", mask_pii: bool = True
) -> list[dict[str, Any]]:
    """Return exportable daily report rows respecting PII masking policy."""
    # RULE-COMP-002: Non-managers must always receive masked PII.
    enforce_mask = mask_pii or requester_role not in {"compliance_admin", "finance_manager"}
    rows = conn.execute(
        """
        SELECT p.payment_id, p.loan_id, p.customer_phone, p.amount, p.status, p.payment_date
        FROM payments p
        WHERE p.payment_date = ? AND p.status = 'SETTLED'
        ORDER BY p.payment_id ASC
        """,
        (target_date,),
    ).fetchall()
    return [
        {
            "payment_id": r["payment_id"],
            "loan_id": r["loan_id"],
            "customer_phone": mask_phone(r["customer_phone"]) if enforce_mask else r["customer_phone"],
            "amount": float(r["amount"]),
            "status": r["status"],
            "payment_date": r["payment_date"],
        }
        for r in rows
    ]
