from pathlib import Path

import pytest

from flip_lab.replay import binary_path, execute, golden_request

pytestmark = pytest.mark.skipif(
    not binary_path().is_file(), reason="build the Rust flip-replay binary for integration tests"
)


def scenarios(request):
    return {scenario["mode"]: scenario for scenario in execute(request)["scenarios"]}


def test_spec_golden_case_and_repeatable_output():
    request = golden_request()
    assert execute(request) == execute(request)
    result = scenarios(request)
    assert result["naive"]["closed_pnl_millis"] == 4_675_000
    assert result["queue"]["closed_pnl_millis"] == 1_890_000
    fills = result["queue"]["fills"]
    assert [(fill["side"], fill["quantity"], fill["price_millis"]) for fill in fills] == [
        ("buy", 700, 100_000), ("sell", 500, 106_000), ("sell", 200, 99_000)
    ]
    assert fills[-1]["mechanism"] == "forced_close"
    assert result["quote_crossing"]["status"] == "entry_expired"


def test_insufficient_close_depth_keeps_inventory_and_no_closed_profit():
    request = golden_request()
    request["books"][-1]["bids"][0]["quantity"] = 125
    result = scenarios(request)["queue"]
    assert result["status"] == "inventory_remaining"
    assert result["inventory"] == result["bought"] - result["sold"] == 75
    assert result["closed_pnl_millis"] is None
    assert result["inventory_reference_millis"] > 0


def test_capture_ending_early_does_not_score_an_unresolved_flip():
    request = golden_request()
    request["books"].pop()
    result = scenarios(request)["queue"]
    assert result["status"] == "incomplete_window"
    assert result["inventory"] == 200
    assert result["closed_pnl_millis"] is None


def test_no_depletion_fill_when_source_gap_is_too_large():
    request = golden_request()
    request["policy"]["max_gap_ms"] = 30_000
    result = scenarios(request)["queue"]
    assert result["bought"] == 0
    assert result["gaps_without_flow"] > 0


def test_crossing_fills_only_visible_size_at_eligible_price():
    request = golden_request()
    request["books"][1]["bids"][0]["price_millis"] = 99_000
    request["books"][1]["asks"] = [
        {"price_millis": 100_000, "quantity": 70},
        {"price_millis": 100_500, "quantity": 400},
    ]
    result = scenarios(request)["quote_crossing"]
    assert result["bought"] == 70
    assert result["sold"] == 70
    assert result["closed_pnl_millis"] is not None


def test_stale_snapshot_is_never_used_for_entry():
    request = golden_request()
    request["books"][0]["source_at_ms"] -= 31_000
    result = scenarios(request)["queue"]
    assert result["skipped_stale_books"] == 1
    assert result["placed_at_ms"] == request["books"][1]["available_at_ms"]


def test_future_books_cannot_change_already_observed_paper_fills():
    request = golden_request()
    original = scenarios(request)["queue"]
    request["books"][-1]["bids"][0]["quantity"] = 10
    changed = scenarios(request)["queue"]
    assert changed["placed_at_ms"] == original["placed_at_ms"]
    assert changed["buy_limit_millis"] == original["buy_limit_millis"]
    assert changed["fills"][:-1] == original["fills"][:-1]
