"""Check both full-fill timings against the original runner with only fills forced."""
from unittest.mock import patch

import pytest

from backtest.engine import FillResult, Tick
from backtest.runner import run_backtest
from scripts.rescore_july import TAX, full_fill


def force(delay):
    def fill(ticks, entry_idx, order_price, horizon_ticks):
        return FillResult(True, entry_idx + delay, order_price)
    return fill


@pytest.mark.parametrize("delay", [0, 1])
@pytest.mark.parametrize("signals", [
    ["flat", "up", "flat", "down", "flat", "down", "down"],
    ["down", "down", "up", "flat", "down", "down", "down"],
    ["down"] * 7,
])
def test_naive_keeps_v1_prices_tax_and_cursor(delay, signals):
    ticks = [Tick(20_000*i, 106+i, 95+2*i) for i in range(len(signals))]
    with patch("backtest.engine.simulate_buy_order", force(delay)), \
            patch("backtest.engine.simulate_sell_order", force(1)):
        trades = run_backtest(ticks, signals, 5, TAX)
    assert full_fill(ticks, signals, delay) == (len(trades), sum(t.net_profit for t in trades))
