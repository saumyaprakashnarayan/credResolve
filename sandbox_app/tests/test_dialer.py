"""Tests for dialer_service.py compliance window (Scenario 3)."""

from sandbox_app.dialer_service import can_place_call


def test_dialer_allows_within_compliant_hours():
    assert can_place_call(10)["allowed"] is True
    assert can_place_call(18)["allowed"] is True


def test_dialer_blocks_after_7pm_for_compliance():
    res = can_place_call(19)
    assert res["allowed"] is False
    assert "RULE-COMP-001" in res["reason"]
