"""
Leaderboard metrics computed from a list of Trade objects (SPEC §5).

Failed trades remain in attempt counts and Sharpe-like returns so they cannot
be silently dropped. Hit rate follows SPEC §5's filled-trades denominator.
Ranking is by backtested performance, not model confidence.
"""

from __future__ import annotations

import math
import statistics
from typing import Sequence

from .engine import DEFAULT_SELL_TAX_PCT, Trade


def _equity_curve(trades: Sequence[Trade]) -> list[float]:
    """Cumulative net_profit after each trade. Failed trades contribute 0."""
    curve = [0.0]
    equity = 0.0
    for t in trades:
        equity += t.net_profit  # 0 for unfilled trades
        curve.append(equity)
    return curve


def hit_rate(trades: Sequence[Trade]) -> float:
    """Fraction of filled trades that were net-profitable (SPEC §5)."""
    filled = [trade for trade in trades if trade.filled]
    if not filled:
        return 0.0
    profitable = sum(1 for trade in filled if trade.net_profit > 0)
    return profitable / len(filled)


def max_drawdown(trades: Sequence[Trade]) -> float:
    """Maximum peak-to-trough drop in the cumulative equity curve."""
    curve = _equity_curve(trades)
    peak = curve[0]
    worst_dd = 0.0
    for v in curve:
        if v > peak:
            peak = v
        dd = peak - v
        if dd > worst_dd:
            worst_dd = dd
    return worst_dd


def sharpe_like(trades: Sequence[Trade]) -> float:
    """
    Sharpe-like ratio: mean(net_profit) / stdev(net_profit) over all trades.
    Includes failed trades (net_profit=0) so losses and timeouts dampen the ratio.
    Returns 0.0 when stdev is 0 or fewer than 2 trades.
    """
    if len(trades) < 2:
        return 0.0
    returns = [t.net_profit for t in trades]
    mean_r = statistics.mean(returns)
    std_r = statistics.stdev(returns)
    return mean_r / std_r if std_r > 0 else 0.0


def buy_and_hold_return(
    buy_price_first: float,
    sell_price_last: float,
    sell_tax_pct: float = DEFAULT_SELL_TAX_PCT,
) -> float:
    """
    Baseline: buy at the first tick's buy_price, hold, insta-sell at the last
    tick's sell_price. Tax applies to that sell exit exactly once.
    Used for comparison against the strategy's total_net_profit.
    """
    return sell_price_last * (1.0 - sell_tax_pct) - buy_price_first


def compute_leaderboard_row(
    product_id: str,
    trades: Sequence[Trade],
    buy_price_first: float,
    sell_price_last: float,
    sell_tax_pct: float = DEFAULT_SELL_TAX_PCT,
) -> dict:
    """Full leaderboard row for one item."""
    if not trades:
        return {
            "product_id": product_id,
            "n_trades": 0,
            "n_filled": 0,
            "n_failed": 0,
            "hit_rate": 0.0,
            "total_net_profit": 0.0,
            "max_drawdown": 0.0,
            "sharpe_like": 0.0,
            "buy_and_hold": buy_and_hold_return(
                buy_price_first, sell_price_last, sell_tax_pct
            ),
        }

    filled_trades = [t for t in trades if t.filled]
    return {
        "product_id": product_id,
        "n_trades": len(trades),
        "n_filled": len(filled_trades),
        "n_failed": len(trades) - len(filled_trades),
        "hit_rate": hit_rate(trades),
        "total_net_profit": sum(t.net_profit for t in trades),
        "max_drawdown": max_drawdown(trades),
        "sharpe_like": sharpe_like(trades),
        "buy_and_hold": buy_and_hold_return(
            buy_price_first, sell_price_last, sell_tax_pct
        ),
    }
