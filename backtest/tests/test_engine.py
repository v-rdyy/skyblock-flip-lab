"""
Automated tests for the backtest fill-simulation engine.

Covers the four test categories mandated by SPEC §9:
  - Tax correctness (a, b, c)
  - Survivorship bias
  - Fill-physicality

Run with: pytest backtest/tests/test_engine.py -v
"""

import pytest
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from backtest.engine import (
    DEFAULT_SELL_TAX_PCT,
    FillResult,
    Tick,
    Trade,
    simulate_buy_order,
    simulate_sell_order,
    simulate_trade,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def ticks(*rows) -> list[Tick]:
    """Build a Tick list from (timestamp, buy_price, sell_price) tuples."""
    return [Tick(timestamp=i * 20_000, buy_price=bp, sell_price=sp)
            for i, (bp, sp) in enumerate(rows)]


# ---------------------------------------------------------------------------
# Tax correctness (SPEC §9)
# ---------------------------------------------------------------------------

class TestTaxCorrectness:
    """
    (a) Tax applies only to the sell leg.
    (b) Buy leg is never taxed.
    (c) Changing sell_tax_pct actually changes net_profit.
    """

    def _filled_trade(self, sell_tax_pct: float) -> Trade:
        # Corrected placement: buy ORDER at BID (sell_price), sell ORDER at ASK (buy_price).
        t = ticks(
            (100.0, 90.0),   # tick 0: entry — buy ORDER at 90 (BID/sell_price)
            (98.0,  88.0),   # tick 1: sell_price=88 ≤ 90 → buy fills at 90; sell ORDER at 98 (ASK/buy_price)
            (102.0, 93.0),   # tick 2: buy_price=102 ≥ 98 → sell fills at 98
        )
        trade = simulate_trade(t, entry_idx=0, model_prediction="up",
                               horizon_ticks=5, sell_tax_pct=sell_tax_pct)
        assert trade is not None and trade.filled
        return trade

    def test_tax_applied_to_sell_leg_amount(self):
        """(a) tax_paid == sell_fill_price * sell_tax_pct"""
        trade = self._filled_trade(sell_tax_pct=0.0125)
        expected_tax = trade.sell_fill_price * 0.0125
        assert trade.tax_paid == pytest.approx(expected_tax)

    def test_net_profit_equals_gross_minus_tax(self):
        """(a) net_profit = gross_profit - tax_paid"""
        trade = self._filled_trade(sell_tax_pct=0.0125)
        assert trade.net_profit == pytest.approx(trade.gross_profit - trade.tax_paid)

    def test_gross_profit_never_includes_tax(self):
        """(a) gross_profit = sell_fill_price - buy_fill_price (no tax baked in)"""
        trade = self._filled_trade(sell_tax_pct=0.0125)
        assert trade.gross_profit == pytest.approx(
            trade.sell_fill_price - trade.buy_fill_price
        )

    def test_buy_leg_not_taxed(self):
        """(b) Tax on the buy leg is always zero — verified via zero-tax baseline."""
        # If the buy leg were taxed, net_profit at tax=0 vs tax>0 would differ
        # by more than sell_price * tax_pct. Confirm only the sell leg changes.
        trade_notax = self._filled_trade(sell_tax_pct=0.0)
        trade_taxed = self._filled_trade(sell_tax_pct=0.05)
        # Difference in net_profit must equal exactly sell_fill_price * 0.05
        diff = trade_notax.net_profit - trade_taxed.net_profit
        assert diff == pytest.approx(trade_taxed.sell_fill_price * 0.05)

    def test_zero_tax_net_equals_gross(self):
        """(b) With sell_tax_pct=0, net_profit == gross_profit."""
        trade = self._filled_trade(sell_tax_pct=0.0)
        assert trade.net_profit == pytest.approx(trade.gross_profit)
        assert trade.tax_paid == pytest.approx(0.0)

    def test_changing_tax_changes_net_profit(self):
        """(c) Different sell_tax_pct values produce different net_profit."""
        t1 = self._filled_trade(sell_tax_pct=0.0125)
        t2 = self._filled_trade(sell_tax_pct=0.0225)   # Mayor Aura spike
        assert t1.net_profit != pytest.approx(t2.net_profit)
        assert t1.net_profit > t2.net_profit  # higher tax → lower profit

    def test_tax_not_applied_to_unfilled_trade(self):
        """(a) Failed trades have tax_paid=0 — no tax on a trade that never completed."""
        t = ticks(
            (100.0, 80.0),
            (101.0, 79.0),  # sell_price=79 <= 100 → buy fills
            # no more ticks — sell never fills
        )
        trade = simulate_trade(t, 0, "up", horizon_ticks=1, sell_tax_pct=0.0125)
        assert trade is not None
        assert not trade.filled
        assert trade.tax_paid == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Survivorship bias (SPEC §9)
# ---------------------------------------------------------------------------

class TestSurvivorshipBias:
    """
    Failed-exit trades (bought but sell leg never filled) must remain in the
    trade list, not be dropped.  Dropping them would inflate hit rate and
    Sharpe-like ratio.
    """

    def test_failed_exit_included_in_trade_list(self):
        """Buy fills but sell never fills — Trade is returned, not None."""
        # Buy ORDER at BID=90 (tick 0). Fill at tick 1 (sell_price=88 ≤ 90).
        # Sell ORDER at ASK=99 (tick 1). Horizon=1 → only tick 2 checked.
        # tick 2: buy_price=97 < 99 → sell does NOT fill.
        t = ticks(
            (100.0, 90.0),   # tick 0: entry — buy ORDER at 90
            (99.0,  88.0),   # tick 1: sell_price=88 ≤ 90 → buy fills; sell ORDER at 99
            (97.0,  86.0),   # tick 2: buy_price=97 < 99 → sell does NOT fill
        )
        trade = simulate_trade(t, 0, "up", horizon_ticks=1, sell_tax_pct=0.0125)
        assert trade is not None, "Failed-exit trade must not be silently dropped"
        assert not trade.filled

    def test_failed_exit_has_buy_fill_recorded(self):
        """buy_fill_tick is set even when sell fails — we entered the position."""
        t = ticks(
            (100.0, 90.0),
            (99.0,  88.0),   # buy fills (sell_price=88 ≤ 90); sell ORDER at 99
            (97.0,  86.0),   # buy_price=97 < 99 → sell does not fill
        )
        trade = simulate_trade(t, 0, "up", horizon_ticks=1, sell_tax_pct=0.0125)
        assert trade.buy_fill_tick >= 0, "buy_fill_tick must record the entry"
        assert trade.sell_fill_tick == -1

    def test_failed_exit_counted_in_leaderboard_without_changing_filled_hit_rate(self):
        """
        Failed exits remain in attempt/failure counts and Sharpe-like returns,
        while SPEC §5 defines hit rate over filled trades only.
        """
        from backtest.metrics import compute_leaderboard_row, hit_rate, sharpe_like

        profitable = Trade(filled=True, net_profit=10.0, gross_profit=10.0)
        failed_exit = Trade(filled=False, net_profit=0.0)  # bought but couldn't exit

        hr_with_failure = hit_rate([profitable, failed_exit])
        hr_without_failure = hit_rate([profitable])

        assert hr_with_failure == pytest.approx(1.0)
        assert hr_without_failure == pytest.approx(1.0)
        assert sharpe_like([profitable, failed_exit]) < sharpe_like(
            [profitable, Trade(filled=True, net_profit=9.0)]
        )
        row = compute_leaderboard_row("ITEM", [profitable, failed_exit], 100.0, 110.0)
        assert row["n_failed"] == 1
        assert row["n_trades"] == 2

    def test_failed_buy_also_kept(self):
        """Buy leg itself never fills — still returned as Trade(filled=False), not None."""
        t = ticks(
            (100.0, 80.0),   # tick 0: entry
            (102.0, 101.0),  # tick 1: sell_price=101 > 100 → buy does NOT fill
        )
        trade = simulate_trade(t, 0, "up", horizon_ticks=1, sell_tax_pct=0.0125)
        assert trade is not None
        assert not trade.filled
        assert trade.buy_fill_tick == -1

    def test_down_prediction_returns_none_not_trade(self):
        """'down' prediction skips entirely — returns None, not a zero-profit Trade."""
        t = ticks((100.0, 90.0), (95.0, 88.0))
        result = simulate_trade(t, 0, "down", horizon_ticks=5, sell_tax_pct=0.0125)
        assert result is None, "'down' must return None, not a Trade object"


# ---------------------------------------------------------------------------
# Fill physicality (SPEC §9)
# ---------------------------------------------------------------------------

class TestFillPhysicality:
    """
    The simulator must NEVER return a fill at a tick where the relevant price
    did not actually cross the order price.
    """

    # -- Buy orders --

    def test_buy_fill_requires_sell_price_at_or_below_order(self):
        """Buy order at 100: only fills when sell_price <= 100."""
        t = ticks(
            (100.0, 80.0),   # entry
            (102.0, 101.0),  # sell_price=101 > 100 → no fill
            (100.0, 100.0),  # sell_price=100 == 100 → fills (boundary)
        )
        result = simulate_buy_order(t, entry_idx=0, order_price=100.0, horizon_ticks=5)
        assert result.filled
        assert result.fill_tick == 2
        assert t[result.fill_tick].sell_price <= 100.0

    def test_buy_never_fills_when_sell_price_always_above(self):
        """If sell_price never drops to order_price, no fill."""
        t = ticks(
            (100.0, 80.0),   # entry
            (102.0, 101.0),  # sell_price=101 > 100
            (103.0, 102.0),  # sell_price=102 > 100
        )
        result = simulate_buy_order(t, entry_idx=0, order_price=100.0, horizon_ticks=5)
        assert not result.filled

    def test_buy_fill_price_matches_order_price(self):
        """Fill price must equal order_price, not the sell_price at that tick."""
        t = ticks(
            (100.0, 80.0),
            (100.0, 95.0),  # sell_price=95 <= 100 → fills; fill_price must be 100
        )
        result = simulate_buy_order(t, entry_idx=0, order_price=100.0, horizon_ticks=5)
        assert result.filled
        assert result.fill_price == pytest.approx(100.0)

    def test_buy_no_fill_within_horizon_even_if_would_fill_later(self):
        """Fill outside the horizon window must not be reported."""
        t = ticks(
            (100.0, 80.0),   # entry
            (102.0, 101.0),  # tick 1: no fill (horizon=1 ends here)
            (100.0, 99.0),   # tick 2: would fill but outside horizon
        )
        result = simulate_buy_order(t, entry_idx=0, order_price=100.0, horizon_ticks=1)
        assert not result.filled

    # -- Sell orders --

    def test_sell_fill_requires_buy_price_at_or_above_order(self):
        """Sell order at 90: only fills when buy_price >= 90."""
        t = ticks(
            (100.0, 80.0),   # entry
            (88.0,  75.0),   # buy_price=88 < 90 → no fill
            (90.0,  78.0),   # buy_price=90 == 90 → fills (boundary)
        )
        result = simulate_sell_order(t, entry_idx=0, order_price=90.0, horizon_ticks=5)
        assert result.filled
        assert result.fill_tick == 2
        assert t[result.fill_tick].buy_price >= 90.0

    def test_sell_never_fills_when_buy_price_always_below(self):
        """If buy_price never reaches order_price, no fill."""
        t = ticks(
            (100.0, 80.0),
            (88.0,  75.0),
            (87.0,  74.0),
        )
        result = simulate_sell_order(t, entry_idx=0, order_price=90.0, horizon_ticks=5)
        assert not result.filled

    def test_sell_fill_price_matches_order_price(self):
        """Fill price must equal order_price, not the buy_price at that tick."""
        t = ticks(
            (100.0, 80.0),
            (95.0,  78.0),  # buy_price=95 >= 90 → fills; fill_price must be 90
        )
        result = simulate_sell_order(t, entry_idx=0, order_price=90.0, horizon_ticks=5)
        assert result.filled
        assert result.fill_price == pytest.approx(90.0)

    def test_sell_no_fill_within_horizon_even_if_would_fill_later(self):
        """Fill outside the horizon must not be reported."""
        t = ticks(
            (100.0, 80.0),   # entry
            (88.0,  75.0),   # tick 1: no fill (horizon=1 ends here)
            (95.0,  80.0),   # tick 2: would fill but outside horizon
        )
        result = simulate_sell_order(t, entry_idx=0, order_price=90.0, horizon_ticks=1)
        assert not result.filled

    # -- End-to-end physicality through simulate_trade --

    def test_full_trade_fill_prices_match_actual_market_prices(self):
        """In a filled round-trip, prices must cross at the fill ticks."""
        # buy ORDER at BID=90 (tick 0); sell ORDER at ASK=98 (tick 1 buy_price).
        t = ticks(
            (100.0, 90.0),   # tick 0: entry — buy ORDER at 90 (BID)
            (98.0,  88.0),   # tick 1: sell_price=88 ≤ 90 → buy fills at 90; sell ORDER at 98 (ASK)
            (102.0, 93.0),   # tick 2: buy_price=102 ≥ 98 → sell fills at 98
        )
        trade = simulate_trade(t, 0, "up", horizon_ticks=5, sell_tax_pct=0.0)
        assert trade is not None and trade.filled
        # buy fill: the observed BID at fill tick must be ≤ our buy order price
        assert t[trade.buy_fill_tick].sell_price <= trade.buy_fill_price
        # sell fill: the observed ASK at fill tick must be ≤ our sell order price
        assert t[trade.sell_fill_tick].buy_price >= trade.sell_fill_price


# ---------------------------------------------------------------------------
# Sanity check: corrected placement can produce positive-net_profit trades
# ---------------------------------------------------------------------------

class TestPositiveProfitSanity:
    """
    Before the order-placement fix, positive gross_profit was structurally
    impossible (buy at ASK ≥ sell at BID always).  These tests confirm the
    corrected placement (buy at BID, sell at ASK) can produce positive profits.
    """

    def test_upward_trend_produces_positive_net_profit(self):
        """Rising market: buy at BID=90, sell later at ASK=105 → profit=15-tax."""
        t = ticks(
            (100.0, 90.0),   # tick 0: entry — buy ORDER at 90 (BID)
            (98.0,  88.0),   # tick 1: sell_price=88 ≤ 90 → buy fills at 90
            (105.0, 97.0),   # tick 2: buy_price=105 ≥ 98 → sell fills at 105
        )
        # sell ORDER is at buy_price[1]=98 (ASK at buy fill tick)
        trade = simulate_trade(t, 0, "up", horizon_ticks=5, sell_tax_pct=0.0125)
        assert trade is not None and trade.filled
        assert trade.gross_profit == pytest.approx(98.0 - 90.0)   # ASK_fill - BID_entry
        assert trade.gross_profit > 0
        assert trade.net_profit > 0

    def test_spread_captured_equals_ask_minus_bid(self):
        """gross_profit == ASK at buy fill tick − BID at entry (the spread captured)."""
        t = ticks(
            (200.0, 180.0),   # tick 0: buy ORDER at 180 (BID)
            (198.0, 177.0),   # tick 1: sell_price=177 ≤ 180 → buy fills; sell ORDER at 198 (ASK)
            (205.0, 190.0),   # tick 2: buy_price=205 ≥ 198 → sell fills at 198
        )
        trade = simulate_trade(t, 0, "up", horizon_ticks=5, sell_tax_pct=0.0)
        assert trade is not None and trade.filled
        bid_at_entry = 180.0
        ask_at_buy_fill = 198.0
        assert trade.gross_profit == pytest.approx(ask_at_buy_fill - bid_at_entry)

    def test_flat_market_still_profitable_via_spread(self):
        """Even in a flat market the spread can be positive after fill."""
        t = ticks(
            (105.0, 95.0),   # tick 0: buy ORDER at 95 (BID)
            (104.0, 94.0),   # tick 1: sell_price=94 ≤ 95 → buy fills; sell ORDER at 104 (ASK)
            (106.0, 96.0),   # tick 2: buy_price=106 ≥ 104 → sell fills at 104
        )
        trade = simulate_trade(t, 0, "up", horizon_ticks=5, sell_tax_pct=0.0125)
        assert trade is not None and trade.filled
        assert trade.gross_profit == pytest.approx(104.0 - 95.0)
        assert trade.gross_profit > 0
        assert trade.net_profit > 0

    def test_old_placement_was_always_loss(self):
        """
        Demonstrates the pre-fix failure: buy at ASK, sell at BID gives negative
        gross_profit.  This verifies the fix was necessary (not just a refactor).
        """
        t = ticks(
            (100.0, 90.0),
            (98.0,  88.0),
            (102.0, 93.0),
        )
        # Manually call with old placement to confirm old model always loses
        buy_fill = simulate_buy_order(t, 0, t[0].buy_price, horizon_ticks=5)  # old: buy at ASK
        assert buy_fill.filled
        sell_fill = simulate_sell_order(t, buy_fill.fill_tick,
                                        t[buy_fill.fill_tick].sell_price,      # old: sell at BID
                                        horizon_ticks=5)
        assert sell_fill.filled
        old_gross = sell_fill.fill_price - buy_fill.fill_price
        assert old_gross <= 0, "Old placement could not produce positive gross_profit"
