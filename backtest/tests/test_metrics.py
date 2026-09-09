"""
Tests for leaderboard metrics (SPEC §5).
"""

import pytest
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from backtest.engine import Trade
from backtest.metrics import (
    buy_and_hold_return,
    compute_leaderboard_row,
    hit_rate,
    max_drawdown,
    sharpe_like,
)


def _trade(net_profit: float, filled: bool = True) -> Trade:
    return Trade(filled=filled, net_profit=net_profit,
                 gross_profit=net_profit, tax_paid=0.0)


class TestHitRate:

    def test_all_profitable(self):
        trades = [_trade(10.0), _trade(5.0), _trade(0.1)]
        assert hit_rate(trades) == pytest.approx(1.0)

    def test_none_profitable(self):
        trades = [_trade(-5.0), _trade(-1.0)]
        assert hit_rate(trades) == pytest.approx(0.0)

    def test_mixed(self):
        trades = [_trade(10.0), _trade(-5.0), _trade(3.0), _trade(-1.0)]
        assert hit_rate(trades) == pytest.approx(2 / 4)

    def test_failed_trades_are_excluded_from_filled_hit_rate(self):
        """Hit rate is profitable fills / all fills; failures are tracked separately."""
        good = _trade(10.0, filled=True)
        bad = _trade(0.0, filled=False)
        assert hit_rate([good, bad]) == pytest.approx(1.0)
        assert hit_rate([good]) == pytest.approx(1.0)

    def test_empty(self):
        assert hit_rate([]) == 0.0

    def test_zero_profit_not_counted_as_hit(self):
        trades = [_trade(0.0)]
        assert hit_rate(trades) == pytest.approx(0.0)


class TestMaxDrawdown:

    def test_no_drawdown(self):
        # monotonically increasing equity
        trades = [_trade(10.0), _trade(5.0), _trade(8.0)]
        assert max_drawdown(trades) == pytest.approx(0.0)

    def test_single_loss(self):
        trades = [_trade(10.0), _trade(-4.0)]
        assert max_drawdown(trades) == pytest.approx(4.0)

    def test_recover_then_lose(self):
        # equity: 0 → 10 → 5 → 12 → 8
        # first drop: 10 → 5 = drawdown 5
        # second drop: 12 → 8 = drawdown 4
        # max is 5
        trades = [_trade(10.0), _trade(-5.0), _trade(7.0), _trade(-4.0)]
        assert max_drawdown(trades) == pytest.approx(5.0)

    def test_worst_drawdown_from_first_peak(self):
        # equity: 0 → 20 → 5; then recovers to 18 → 15
        # worst dd: 20 → 5 = 15
        trades = [_trade(20.0), _trade(-15.0), _trade(13.0), _trade(-3.0)]
        assert max_drawdown(trades) == pytest.approx(15.0)

    def test_empty(self):
        assert max_drawdown([]) == pytest.approx(0.0)

    def test_all_losses(self):
        trades = [_trade(-5.0), _trade(-3.0)]
        # equity: 0 → -5 → -8; worst dd from 0 to -8 = 8
        assert max_drawdown(trades) == pytest.approx(8.0)


class TestSharpeLike:

    def test_positive_sharpe(self):
        trades = [_trade(10.0), _trade(8.0), _trade(12.0)]
        assert sharpe_like(trades) > 0

    def test_mixed_returns(self):
        trades = [_trade(10.0), _trade(-5.0)]
        result = sharpe_like(trades)
        # mean=2.5, std=10.607 → sharpe≈0.236
        assert isinstance(result, float)

    def test_all_same_returns_gives_zero(self):
        trades = [_trade(5.0), _trade(5.0), _trade(5.0)]
        assert sharpe_like(trades) == pytest.approx(0.0)

    def test_single_trade_gives_zero(self):
        assert sharpe_like([_trade(10.0)]) == pytest.approx(0.0)

    def test_empty(self):
        assert sharpe_like([]) == pytest.approx(0.0)

    def test_failed_trades_dampen_sharpe(self):
        """Including failed (net=0) trades lowers Sharpe vs only counting wins."""
        good_trades = [_trade(10.0), _trade(8.0), _trade(12.0)]
        with_failures = good_trades + [_trade(0.0, filled=False), _trade(0.0, filled=False)]
        assert sharpe_like(with_failures) < sharpe_like(good_trades)


class TestBuyAndHoldReturn:

    def test_positive_return(self):
        assert buy_and_hold_return(100.0, 120.0) == pytest.approx(18.5)

    def test_negative_return(self):
        assert buy_and_hold_return(100.0, 80.0) == pytest.approx(-21.0)

    def test_zero_return(self):
        assert buy_and_hold_return(100.0, 100.0) == pytest.approx(-1.25)

    def test_tax_rate_is_configurable(self):
        assert buy_and_hold_return(100.0, 120.0, sell_tax_pct=0.0) == pytest.approx(20.0)
        assert buy_and_hold_return(100.0, 120.0, sell_tax_pct=0.0225) == pytest.approx(17.3)


class TestComputeLeaderboardRow:

    def test_full_row_keys_present(self):
        trades = [_trade(10.0), _trade(-5.0), _trade(0.0, filled=False)]
        row = compute_leaderboard_row("ITEM_A", trades, 100.0, 110.0)
        for key in ("product_id", "n_trades", "n_filled", "n_failed",
                    "hit_rate", "total_net_profit", "max_drawdown",
                    "sharpe_like", "buy_and_hold"):
            assert key in row

    def test_counts_correct(self):
        trades = [_trade(10.0), _trade(-5.0), _trade(0.0, filled=False)]
        row = compute_leaderboard_row("ITEM_A", trades, 100.0, 110.0)
        assert row["n_trades"] == 3
        assert row["n_filled"] == 2
        assert row["n_failed"] == 1

    def test_empty_trades(self):
        row = compute_leaderboard_row("ITEM_A", [], 100.0, 110.0)
        assert row["n_trades"] == 0
        assert row["buy_and_hold"] == pytest.approx(8.625)


class TestRunnerIntegration:
    """Light integration test: runner produces non-empty trade list with all stubs."""

    def test_stub_predictions_produce_trades(self):
        from backtest.runner import run_backtest
        from backtest.engine import Tick

        # Corrected placement: buy ORDER at BID (sell_price), sell ORDER at ASK (buy_price).
        t = [
            Tick(0,        100.0, 90.0),   # entry 1: buy ORDER at 90
            Tick(20_000,   99.0,  88.0),   # sell_price=88 ≤ 90 → buy fills; sell ORDER at 99
            Tick(40_000,   102.0, 95.0),   # buy_price=102 ≥ 99 → sell fills
            Tick(60_000,   103.0, 92.0),   # entry 2: buy ORDER at 92
            Tick(80_000,   104.0, 90.0),   # sell_price=90 ≤ 92 → buy fills; sell ORDER at 104
            Tick(100_000,  106.0, 96.0),   # buy_price=106 ≥ 104 → sell fills
        ]
        preds = ["up"] * len(t)
        trades = run_backtest(t, preds, horizon_ticks=5, sell_tax_pct=0.0125)
        assert len(trades) >= 1
        assert all(isinstance(tr, Trade) for tr in trades)

    def test_all_down_produces_no_trades(self):
        from backtest.runner import run_backtest
        from backtest.engine import Tick

        t = [Tick(i * 20_000, 100.0, 90.0) for i in range(10)]
        preds = ["down"] * len(t)
        trades = run_backtest(t, preds, horizon_ticks=5, sell_tax_pct=0.0125)
        assert trades == []

    def test_train_test_split_temporal(self):
        from backtest.runner import train_test_split
        from backtest.engine import Tick

        t = [Tick(i * 20_000, 100.0, 90.0) for i in range(10)]
        train, test = train_test_split(t, train_frac=0.8)
        # train must all come before test (strict temporal ordering)
        assert train[-1].timestamp < test[0].timestamp
        assert len(train) == 8
        assert len(test) == 2

    def test_train_test_no_shuffle(self):
        """Test set must be contiguous at the end, not interleaved."""
        from backtest.runner import train_test_split
        from backtest.engine import Tick

        t = [Tick(i * 20_000, 100.0, 90.0) for i in range(20)]
        _, test = train_test_split(t, train_frac=0.8)
        timestamps = [tk.timestamp for tk in test]
        assert timestamps == sorted(timestamps), "Test set must be in time order"
