"""
sandbox_app/reconciliation_service.py — Settlement & Reversal Netting Service

WHAT:  Computes net settled recovery across SETTLED and REVERSED transactions.
WHY:   Contains a multi-factor bug designed for Scenario 5 (Failed Autonomous
       Resolution): `compute_net_recovery` ignores status completely OR if a
       naive patch only filters `status == 'SETTLED'`, it fails the regression
       test requiring `REVERSED` transactions to be subtracted AND fee rebates
       handled! This exercises real pytest failure inspection and recovery.
"""

from __future__ import annotations

from typing import Iterable


def compute_net_recovery(transactions: Iterable[dict]) -> float:
    """Compute net recovery across payment ledger records.

    Expected accounting logic:
      - status == 'SETTLED': add `amount`
      - status == 'REVERSED': subtract `amount`
      - status in {'PENDING', 'FAILED'}: ignore (0 contribution)
    """
    # INTENTIONAL BUG (Scenario 5): Sums everything blindly; furthermore, a naive
    # fix that only includes SETTLED will still fail when REVERSED rows exist.
    total = 0.0
    for txn in transactions:
        total += float(txn.get("amount", 0.0))
    return round(total, 2)
