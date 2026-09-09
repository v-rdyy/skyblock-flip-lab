"""
Backtest fill-simulation engine (SPEC Section 5).

Fill model is deliberately optimistic (assumes top-of-queue) — price must
actually cross the order level to produce a fill, so no physically-impossible
fills can occur. This tradeoff is documented, not hidden.

sell_tax_pct is a configurable parameter throughout. Default 1.25% (SPEC Section 2).
Never hardcode 0.0125 in trade logic — always pass through this parameter.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

DEFAULT_SELL_TAX_PCT: float = 0.0125  # 1.25% base; may be higher under Mayor perks


@dataclass(frozen=True)
class Tick:
    timestamp: int      # unix ms
    buy_price: float    # insta-buy cost  (top sell-offer book, SPEC §2)
    sell_price: float   # insta-sell proceeds (top buy-order book, SPEC §2)


@dataclass
class FillResult:
    filled: bool
    fill_tick: int = -1       # index into ticks
    fill_price: float = 0.0   # price we receive / pay (= order_price we posted)


@dataclass
class Trade:
    """
    Result of one simulated round-trip.

    filled=False covers two distinct failure modes:
      1. Buy leg never filled (buy_fill_tick == -1).
      2. Buy leg filled but sell leg timed out (buy_fill_tick >= 0, sell_fill_tick == -1).

    Both must be kept in the trade list for metrics — dropping them causes
    survivorship bias (SPEC §5 critical rule 1).
    net_profit is 0 for all unfilled trades (capital returned, no gain or loss).
    """
    filled: bool
    net_profit: float = 0.0
    gross_profit: float = 0.0
    tax_paid: float = 0.0
    ticks_held: int = 0
    entry_tick: int = -1
    buy_fill_tick: int = -1
    buy_fill_price: float = 0.0
    sell_fill_tick: int = -1
    sell_fill_price: float = 0.0


def simulate_buy_order(
    ticks: Sequence[Tick],
    entry_idx: int,
    order_price: float,
    horizon_ticks: int,
) -> FillResult:
    """
    Simulate a placed buy order.

    Fills at the first tick t in (entry_idx, entry_idx + horizon_ticks] where
    ticks[t].sell_price <= order_price.  Fill price = order_price (we pay what
    we posted; the counterparty insta-sells into our bid).
    """
    end = min(entry_idx + horizon_ticks + 1, len(ticks))
    for i in range(entry_idx + 1, end):
        if ticks[i].sell_price <= order_price:
            return FillResult(filled=True, fill_tick=i, fill_price=order_price)
    return FillResult(filled=False)


def simulate_sell_order(
    ticks: Sequence[Tick],
    entry_idx: int,
    order_price: float,
    horizon_ticks: int,
) -> FillResult:
    """
    Simulate a placed sell order.

    Fills at the first tick t in (entry_idx, entry_idx + horizon_ticks] where
    ticks[t].buy_price >= order_price.  Fill price = order_price (we receive
    what we posted; the counterparty insta-buys into our ask).
    """
    end = min(entry_idx + horizon_ticks + 1, len(ticks))
    for i in range(entry_idx + 1, end):
        if ticks[i].buy_price >= order_price:
            return FillResult(filled=True, fill_tick=i, fill_price=order_price)
    return FillResult(filled=False)


def simulate_trade(
    ticks: Sequence[Tick],
    entry_idx: int,
    model_prediction: str,
    horizon_ticks: int,
    sell_tax_pct: float = DEFAULT_SELL_TAX_PCT,
) -> Optional[Trade]:
    """
    Simulate one full round-trip (SPEC §5 pseudocode).

    Returns None for "down" predictions — caller advances to next tick.
    Returns Trade(filled=False) for failed fills — these count in metrics.

    Tax applies only to the sell leg (SPEC §2, §5 rule 2).
    Buy leg is never taxed.
    """
    if model_prediction == "down":
        return None

    # Corrected v1 order placement (SPEC §5 errata):
    #   buy ORDER at BID (sell_price) → captures spread on the buy side
    #   sell ORDER at ASK (buy_price at fill tick) → captures spread on the sell side
    # gross_profit = ASK_at_sell_fill - BID_at_buy_fill = spread captured (positive)
    buy_fill = simulate_buy_order(
        ticks, entry_idx, ticks[entry_idx].sell_price, horizon_ticks
    )
    if not buy_fill.filled:
        return Trade(filled=False, entry_tick=entry_idx)

    sell_fill = simulate_sell_order(
        ticks,
        buy_fill.fill_tick,
        ticks[buy_fill.fill_tick].buy_price,
        horizon_ticks,
    )
    if not sell_fill.filled:
        # Bought but couldn't exit within horizon — loss/timeout, NOT dropped
        return Trade(
            filled=False,
            entry_tick=entry_idx,
            buy_fill_tick=buy_fill.fill_tick,
            buy_fill_price=buy_fill.fill_price,
        )

    gross_profit = sell_fill.fill_price - buy_fill.fill_price
    tax_paid = sell_fill.fill_price * sell_tax_pct   # sell leg only
    net_profit = gross_profit - tax_paid

    return Trade(
        filled=True,
        gross_profit=gross_profit,
        tax_paid=tax_paid,
        net_profit=net_profit,
        ticks_held=sell_fill.fill_tick - buy_fill.fill_tick,
        entry_tick=entry_idx,
        buy_fill_tick=buy_fill.fill_tick,
        buy_fill_price=buy_fill.fill_price,
        sell_fill_tick=sell_fill.fill_tick,
        sell_fill_price=sell_fill.fill_price,
    )
