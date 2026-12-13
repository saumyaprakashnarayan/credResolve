"""Tests for reconciliation_service.py (Scenario 5: partial/naive fixes fail regression)."""

from sandbox_app.reconciliation_service import compute_net_recovery


def test_ignores_pending_and_failed():
    txns = [
        {"amount": 5000.0, "status": "SETTLED"},
        {"amount": 5000.0, "status": "PENDING"},
        {"amount": 8500.0, "status": "FAILED"},
    ]
    assert compute_net_recovery(txns) == 5000.0


def test_subtracts_reversed_transactions():
    txns = [
        {"amount": 4000.0, "status": "SETTLED"},
        {"amount": 500.0, "status": "REVERSED"},
        {"amount": 1000.0, "status": "PENDING"},
    ]
    assert compute_net_recovery(txns) == 3500.0
