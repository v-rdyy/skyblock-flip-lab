"""
Automated tests for Stage 1: Tradability Screening.

Run with: pytest screen/tests/test_screener.py -v
"""

import sys
import os
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from screener import compute_metrics, screen, ItemMetrics


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

def _api_response(*items) -> dict:
    """Build a minimal fake API response."""
    products = {}
    for product_id, buy_price, sell_price, buy_week, sell_week, buy_orders, sell_orders in items:
        products[product_id] = {
            "quick_status": {
                "buyPrice": buy_price,
                "sellPrice": sell_price,
                "buyMovingWeek": buy_week,
                "sellMovingWeek": sell_week,
                "buyOrders": buy_orders,
                "sellOrders": sell_orders,
            }
        }
    return {"success": True, "products": products}


ITEM_A = ("ENCHANTED_SUGAR", 120.0, 100.0, 800_000, 700_000, 50, 40)
ITEM_B = ("ENCHANTED_IRON", 200.0, 140.0, 2_000_000, 1_500_000, 100, 80)
ITEM_C = ("WHEAT", 5.0, 4.5, 100_000, 90_000, 10, 8)


# ---------------------------------------------------------------------------
# compute_metrics: field correctness
# ---------------------------------------------------------------------------

class TestComputeMetrics:

    def test_mid_price(self):
        data = _api_response(ITEM_A)
        [m] = compute_metrics(data)
        assert m.mid_price == pytest.approx((120.0 + 100.0) / 2.0)

    def test_spread_is_buy_minus_sell(self):
        """spread must be buy_price - sell_price (positive), NOT sell - buy."""
        data = _api_response(ITEM_A)
        [m] = compute_metrics(data)
        assert m.spread == pytest.approx(120.0 - 100.0)
        assert m.spread > 0

    def test_spread_pct(self):
        data = _api_response(ITEM_A)
        [m] = compute_metrics(data)
        expected = (120.0 - 100.0) / 110.0
        assert m.spread_pct == pytest.approx(expected)

    def test_weekly_volume_is_sum_of_both_sides(self):
        data = _api_response(ITEM_A)
        [m] = compute_metrics(data)
        # ITEM_A: buyMovingWeek=800_000, sellMovingWeek=700_000
        assert m.weekly_volume == 800_000 + 700_000

    def test_buy_sell_order_counts(self):
        data = _api_response(ITEM_A)
        [m] = compute_metrics(data)
        assert m.buy_orders == 50
        assert m.sell_orders == 40

    def test_product_id_preserved(self):
        data = _api_response(ITEM_A)
        [m] = compute_metrics(data)
        assert m.product_id == "ENCHANTED_SUGAR"

    def test_multiple_items_parsed(self):
        data = _api_response(ITEM_A, ITEM_B, ITEM_C)
        metrics = compute_metrics(data)
        assert len(metrics) == 3
        ids = {m.product_id for m in metrics}
        assert ids == {"ENCHANTED_SUGAR", "ENCHANTED_IRON", "WHEAT"}

    def test_zero_buy_price_excluded(self):
        data = _api_response(("BAD_ITEM", 0.0, 100.0, 0, 0, 0, 0))
        assert compute_metrics(data) == []

    def test_zero_sell_price_excluded(self):
        data = _api_response(("BAD_ITEM", 100.0, 0.0, 0, 0, 0, 0))
        assert compute_metrics(data) == []

    def test_inverted_prices_excluded(self):
        """buy_price < sell_price would indicate bad data — skip."""
        data = _api_response(("BAD_ITEM", 50.0, 100.0, 0, 0, 0, 0))
        assert compute_metrics(data) == []

    def test_empty_products(self):
        assert compute_metrics({"products": {}}) == []

    def test_missing_quick_status_excluded(self):
        data = {"products": {"GHOST": {}}}
        assert compute_metrics(data) == []


# ---------------------------------------------------------------------------
# screen: filtering and ranking
# ---------------------------------------------------------------------------

class TestScreen:

    def setup_method(self):
        data = _api_response(ITEM_A, ITEM_B, ITEM_C)
        self.metrics = compute_metrics(data)

    def test_no_filters_returns_all(self):
        result = screen(self.metrics)
        assert len(result) == 3

    def test_min_weekly_volume_filter(self):
        # ITEM_C weekly_volume = 190_000, ITEM_A = 1_500_000, ITEM_B = 3_500_000
        result = screen(self.metrics, min_weekly_volume=500_000)
        ids = {m.product_id for m in result}
        assert "WHEAT" not in ids
        assert "ENCHANTED_SUGAR" in ids
        assert "ENCHANTED_IRON" in ids

    def test_max_spread_pct_filter(self):
        # ITEM_A spread_pct = 20/110 ≈ 0.182
        # ITEM_B spread_pct = 60/170 ≈ 0.353
        # ITEM_C spread_pct = 0.5/4.75 ≈ 0.105
        result = screen(self.metrics, max_spread_pct=0.15)
        ids = {m.product_id for m in result}
        assert "WHEAT" in ids
        assert "ENCHANTED_SUGAR" not in ids
        assert "ENCHANTED_IRON" not in ids

    def test_min_price_filter(self):
        result = screen(self.metrics, min_price=50.0)
        ids = {m.product_id for m in result}
        assert "WHEAT" not in ids
        assert "ENCHANTED_SUGAR" in ids
        assert "ENCHANTED_IRON" in ids

    def test_top_n_limits_results(self):
        result = screen(self.metrics, top_n=2)
        assert len(result) == 2

    def test_top_n_respects_ranking(self):
        result = screen(self.metrics, top_n=1)
        # ITEM_C has the lowest spread_pct (~0.105) so it should rank first
        assert result[0].product_id == "WHEAT"

    def test_ranking_is_spread_pct_ascending(self):
        result = screen(self.metrics)
        spread_pcts = [m.spread_pct for m in result]
        assert spread_pcts == sorted(spread_pcts)

    def test_combined_filters(self):
        # High volume + tight spread: ITEM_A passes volume (1.5M) but spread is 0.182
        # ITEM_C: volume 190k fails min_volume=500k
        result = screen(self.metrics, min_weekly_volume=500_000, max_spread_pct=0.20)
        ids = {m.product_id for m in result}
        assert "ENCHANTED_SUGAR" in ids
        assert "WHEAT" not in ids   # fails volume
        assert "ENCHANTED_IRON" not in ids  # fails spread

    def test_empty_input(self):
        assert screen([]) == []

    def test_filter_removes_all(self):
        result = screen(self.metrics, min_weekly_volume=999_999_999)
        assert result == []

    def test_top_n_larger_than_filtered_set(self):
        result = screen(self.metrics, top_n=100)
        assert len(result) == 3


# ---------------------------------------------------------------------------
# Spread sign invariant
# ---------------------------------------------------------------------------

class TestMinSideOrders:
    """Asymmetric thin books must be excluded when min_side_orders is set."""

    def setup_method(self):
        # ITEM_A: buy_orders=50, sell_orders=40  — both sides ok
        # ITEM_B: buy_orders=100, sell_orders=80 — both sides ok
        # ITEM_C: buy_orders=10, sell_orders=8   — thin on both sides
        items = [
            # id,          bp,     sp,     bwk,       swk,      bo,  so
            ("DEEP_ITEM",  120.0,  100.0,  800_000,   700_000,  50,  40),
            ("FAT_ITEM",   200.0,  140.0,  2_000_000, 1_500_000, 100, 80),
            ("THIN_ITEM",  5.0,    4.5,    100_000,   90_000,    10,   8),
            ("ASYM_ITEM",  150.0,  130.0,  500_000,   400_000,  200,  5),  # thin sell side only
        ]
        self.metrics = compute_metrics(_api_response(*items))

    def test_thin_both_sides_excluded(self):
        result = screen(self.metrics, min_side_orders=20)
        ids = {m.product_id for m in result}
        assert "THIN_ITEM" not in ids

    def test_asymmetric_thin_sell_excluded(self):
        # ASYM_ITEM has 200 buy orders but only 5 sell orders — must be excluded
        result = screen(self.metrics, min_side_orders=20)
        ids = {m.product_id for m in result}
        assert "ASYM_ITEM" not in ids

    def test_deep_items_survive(self):
        result = screen(self.metrics, min_side_orders=20)
        ids = {m.product_id for m in result}
        assert "DEEP_ITEM" in ids
        assert "FAT_ITEM" in ids

    def test_no_filter_keeps_all(self):
        result = screen(self.metrics, min_side_orders=None)
        assert len(result) == 4

    def test_at_exact_threshold_survives(self):
        # THIN_ITEM has 10 buy / 8 sell; threshold=8 should pass sell side exactly
        result = screen(self.metrics, min_side_orders=8)
        ids = {m.product_id for m in result}
        assert "THIN_ITEM" in ids

    def test_one_below_threshold_excluded(self):
        # sell_orders=8, threshold=9 → excluded
        result = screen(self.metrics, min_side_orders=9)
        ids = {m.product_id for m in result}
        assert "THIN_ITEM" not in ids


class TestSpreadSignInvariant:
    """
    SPEC.md Section 3 lists spread = sell_price - buy_price (negative).
    This suite asserts the implementation uses buy_price - sell_price (positive)
    and documents the deviation clearly.
    """

    def test_spread_always_positive(self):
        items = [
            ("A", 100.0, 90.0, 0, 0, 0, 0),
            ("B", 1000.0, 950.0, 0, 0, 0, 0),
            ("C", 5.0, 4.0, 0, 0, 0, 0),
        ]
        data = _api_response(*items)
        for m in compute_metrics(data):
            assert m.spread > 0, f"{m.product_id}: spread={m.spread} is not positive"

    def test_spread_pct_in_zero_one_range(self):
        items = [("X", 100.0, 80.0, 0, 0, 0, 0)]
        data = _api_response(*items)
        [m] = compute_metrics(data)
        assert 0.0 < m.spread_pct < 1.0
