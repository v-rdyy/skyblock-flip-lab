"""Adapter for the unmodified v1 simulator. Never impute quick status from book levels."""
from __future__ import annotations

from backtest.engine import Tick, simulate_trade


def replay_v1(request: dict) -> dict:
    policy = request["policy"]
    start = policy["decision_at_ms"] + policy["entry_delay_ms"]
    deadline = start + policy["horizon_ms"]
    row = dict(mode="v1", status="no_eligible_entry", placed_at_ms=None, buy_limit_millis=None,
               bought=0, sold=0, inventory=0, net_cash_change_millis=0, closed_pnl_millis=None,
               legacy_pnl_coins=None, cash_coins=0.0, tax_millis=0, fills=[])
    books = [b for b in request["books"] if b["available_at_ms"] >= start]
    while books and books[0]["available_at_ms"]-books[0]["source_at_ms"] > policy["max_quote_age_ms"]:
        books.pop(0)
    if not books or books[0]["available_at_ms"] >= deadline:
        return row
    if not books[0].get("quick"):
        row["status"] = "quick_status_unavailable"
        return row
    # Never substitute the next entry if the first book has no quick status.
    # The original tick converter excludes invalid/missing prices.
    books = [b for b in books if b.get("quick")][:11]
    ticks = [Tick(b["source_at_ms"], b["quick"]["ask"], b["quick"]["bid"]) for b in books]
    trade = simulate_trade(ticks, 0, "flat", 5, policy["sell_tax_bps"]/10_000)
    qty = policy["quantity"]  # exact July size is one. UI can scale independent copies.
    row.update(placed_at_ms=books[0]["available_at_ms"],
               buy_limit_millis=round(ticks[0].sell_price*1000))

    def leg(side, i, price):
        b = books[i]
        row["fills"].append(dict(side=side, mechanism="v1_same_side", quantity=qty,
                                 source_at_ms=b["source_at_ms"], available_at_ms=b["available_at_ms"],
                                 price_millis=round(price*1000), fee_millis=row["tax_millis"]))

    if trade.buy_fill_tick >= 0:
        row.update(bought=qty, inventory=qty, cash_coins=-trade.buy_fill_price*qty,
                   net_cash_change_millis=-round(trade.buy_fill_price*qty*1000))
        leg("buy", trade.buy_fill_tick, trade.buy_fill_price)
    if trade.filled:
        row.update(sold=qty, inventory=0, status="closed", tax_millis=round(trade.tax_paid*qty*1000),
                   net_cash_change_millis=round(trade.net_profit*qty*1000),
                   closed_pnl_millis=round(trade.net_profit*qty*1000),
                   legacy_pnl_coins=trade.net_profit*qty, cash_coins=trade.net_profit*qty)
        leg("sell", trade.sell_fill_tick, trade.sell_fill_price)
    elif len(ticks) <= max(0, trade.buy_fill_tick)+5:
        row["status"] = "incomplete_window"
    else:
        # Preserve both the historical result and the exposure that v1 erased.
        row["legacy_pnl_coins"] = 0.0
        row["status"] = "exit_timeout" if row["inventory"] else "entry_expired"
        if not row["inventory"]:
            row["closed_pnl_millis"] = 0
    return row
