"""
Backtest runner: loads historical tick CSVs, applies train/test split,
runs fill simulation, and outputs leaderboard metrics.

CSV format (one row per tick, one file per item or all items):
  product_id,timestamp,buy_price,sell_price,buy_volume,sell_volume,buy_orders,sell_orders

Predictions are supplied externally (from a model or stub). The runner itself
is model-agnostic — it accepts a list of prediction strings aligned to ticks.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Callable, Optional, Sequence

from .engine import DEFAULT_SELL_TAX_PCT, Tick, Trade, simulate_trade
from .metrics import compute_leaderboard_row


def load_ticks_csv(path: str | Path, product_id: Optional[str] = None) -> list[Tick]:
    """
    Load ticks from a CSV file. If product_id is given, filter to that item.
    Rows are sorted by timestamp ascending.
    """
    rows = []
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if product_id is not None and row.get("product_id") != product_id:
                continue
            rows.append(
                Tick(
                    timestamp=int(row["timestamp"]),
                    buy_price=float(row["buy_price"]),
                    sell_price=float(row["sell_price"]),
                )
            )
    rows.sort(key=lambda t: t.timestamp)
    return rows


def train_test_split(
    ticks: list[Tick], train_frac: float = 0.8
) -> tuple[list[Tick], list[Tick]]:
    """
    Strict temporal split — no shuffling.
    Train set = first train_frac fraction; test set = remainder.
    """
    if not 0.0 < train_frac < 1.0:
        raise ValueError(f"train_frac must be in (0, 1), got {train_frac}")
    split = int(len(ticks) * train_frac)
    return ticks[:split], ticks[split:]


def run_backtest(
    ticks: Sequence[Tick],
    predictions: Sequence[str],
    horizon_ticks: int,
    sell_tax_pct: float = DEFAULT_SELL_TAX_PCT,
) -> list[Trade]:
    """
    Run the fill simulation across a tick sequence.

    predictions[i] is the model signal at ticks[i]: "up", "down", or "flat".
    "down" skips the trade at that tick.
    After a completed trade (or a buy-filled-but-sell-failed trade), the cursor
    advances past the used horizon to avoid overlapping positions.

    All Trade objects are returned — including failed ones (SPEC §5 rule 1).
    """
    if len(predictions) < len(ticks):
        raise ValueError(
            f"predictions length {len(predictions)} < ticks length {len(ticks)}"
        )

    trades: list[Trade] = []
    i = 0
    while i < len(ticks):
        trade = simulate_trade(ticks, i, predictions[i], horizon_ticks, sell_tax_pct)

        if trade is None:
            # "down" prediction — no trade, advance one tick
            i += 1
            continue

        trades.append(trade)

        if trade.sell_fill_tick >= 0:
            # Both legs filled — resume after exit
            i = trade.sell_fill_tick + 1
        elif trade.buy_fill_tick >= 0:
            # Bought but sell timed out — advance past buy horizon to avoid re-entry
            i = trade.buy_fill_tick + horizon_ticks + 1
        else:
            # Buy leg never filled — try next tick
            i += 1

    return trades


def run_item_backtest(
    ticks: Sequence[Tick],
    prediction_fn: Callable[[int, Tick], str],
    horizon_ticks: int,
    sell_tax_pct: float = DEFAULT_SELL_TAX_PCT,
) -> list[Trade]:
    """
    Variant of run_backtest that accepts a per-tick callable instead of a list.
    Useful for plugging in a live model: prediction_fn(tick_index, tick) -> str.
    """
    predictions = [prediction_fn(i, t) for i, t in enumerate(ticks)]
    return run_backtest(ticks, predictions, horizon_ticks, sell_tax_pct)


def backtest_csv(
    csv_path: str | Path,
    product_id: str,
    predictions: Sequence[str],
    horizon_ticks: int,
    train_frac: float = 0.8,
    sell_tax_pct: float = DEFAULT_SELL_TAX_PCT,
) -> dict:
    """
    Full pipeline: load CSV → split → run backtest on test set → metrics.
    Returns a leaderboard row dict.
    """
    all_ticks = load_ticks_csv(csv_path, product_id=product_id)
    _, test_ticks = train_test_split(all_ticks, train_frac=train_frac)

    # Align predictions to the test window
    split = int(len(all_ticks) * train_frac)
    test_predictions = list(predictions)[split: split + len(test_ticks)]

    trades = run_backtest(test_ticks, test_predictions, horizon_ticks, sell_tax_pct)

    buy_price_first = test_ticks[0].buy_price if test_ticks else 0.0
    sell_price_last = test_ticks[-1].sell_price if test_ticks else 0.0

    return compute_leaderboard_row(
        product_id,
        trades,
        buy_price_first,
        sell_price_last,
        sell_tax_pct,
    )
