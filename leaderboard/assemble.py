"""Assemble strategy comparisons and rank items by held-out backtests."""

from __future__ import annotations

import argparse
import csv
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Mapping, Sequence

from backtest.engine import DEFAULT_SELL_TAX_PCT, Tick, Trade
from backtest.metrics import compute_leaderboard_row
from backtest.runner import run_backtest
from features.backfill import load_raw_ticks


STRATEGY_ORDER = (
    "pure_market_making",
    "momentum_following",
    "ml_gated",
)


def load_products(path: str | Path) -> list[str]:
    with open(path) as handle:
        payload = json.load(handle)
    if not isinstance(payload, list) or not all(
        isinstance(product_id, str) and product_id for product_id in payload
    ):
        raise ValueError("products file must contain a JSON array of product ids")
    return payload


def load_test_predictions(path: str | Path) -> dict[int, dict[str, Any]]:
    predictions = {}
    with open(path, newline="") as handle:
        for row in csv.DictReader(handle):
            timestamp = int(row["timestamp"])
            predictions[timestamp] = {
                "timestamp": timestamp,
                "actual_label": row["actual_label"],
                "prediction": row["prediction"],
                "confidence": float(row["confidence"]),
                "prob_down": float(row["prob_down"]),
                "prob_flat": float(row["prob_flat"]),
                "prob_up": float(row["prob_up"]),
            }
    return predictions


def _momentum_predictions(ticks: Sequence[Tick], window: int = 5) -> list[str]:
    predictions = []
    mids = [(tick.buy_price + tick.sell_price) / 2.0 for tick in ticks]
    for idx, mid_price in enumerate(mids):
        if idx < window or mids[idx - window] == 0.0:
            predictions.append("down")
            continue
        momentum = (mid_price - mids[idx - window]) / mids[idx - window]
        predictions.append("up" if momentum > 0 else "down")
    return predictions


def _trade_event_tick(trade: Trade, tick_count: int) -> int:
    if trade.sell_fill_tick >= 0:
        return trade.sell_fill_tick
    if trade.buy_fill_tick >= 0:
        return trade.buy_fill_tick
    return max(0, min(trade.entry_tick, tick_count - 1))


def _strategy_detail(
    product_id: str,
    ticks: Sequence[Tick],
    predictions: Sequence[str],
    horizon_ticks: int,
    sell_tax_pct: float,
) -> dict[str, Any]:
    trades = run_backtest(ticks, predictions, horizon_ticks, sell_tax_pct)
    buy_price_first = ticks[0].buy_price if ticks else 0.0
    sell_price_last = ticks[-1].sell_price if ticks else 0.0
    metrics = compute_leaderboard_row(
        product_id,
        trades,
        buy_price_first,
        sell_price_last,
        sell_tax_pct,
    )
    failed_exits = sum(
        trade.buy_fill_tick >= 0 and trade.sell_fill_tick < 0 for trade in trades
    )
    metrics["failed_exit_count"] = failed_exits
    metrics["failed_buy_count"] = metrics["n_failed"] - failed_exits
    metrics["fill_rate"] = (
        metrics["n_filled"] / metrics["n_trades"] if metrics["n_trades"] else 0.0
    )

    equity = 0.0
    peak = 0.0
    curve = [
        {
            "timestamp": ticks[0].timestamp if ticks else 0,
            "equity": 0.0,
            "drawdown": 0.0,
        }
    ]
    serialized_trades = []
    for trade in trades:
        equity += trade.net_profit
        peak = max(peak, equity)
        event_idx = _trade_event_tick(trade, len(ticks))
        curve.append(
            {
                "timestamp": ticks[event_idx].timestamp,
                "equity": equity,
                "drawdown": peak - equity,
            }
        )
        trade_payload = asdict(trade)
        trade_payload["entry_timestamp"] = (
            ticks[trade.entry_tick].timestamp if trade.entry_tick >= 0 else None
        )
        trade_payload["buy_fill_timestamp"] = (
            ticks[trade.buy_fill_tick].timestamp if trade.buy_fill_tick >= 0 else None
        )
        trade_payload["sell_fill_timestamp"] = (
            ticks[trade.sell_fill_tick].timestamp if trade.sell_fill_tick >= 0 else None
        )
        serialized_trades.append(trade_payload)

    return {
        "metrics": metrics,
        "equity_curve": curve,
        "trades": serialized_trades,
    }


def assemble_item(
    product_id: str,
    ticks_path: str | Path,
    model_dir: str | Path,
    horizon_ticks: int = 5,
    sell_tax_pct: float = DEFAULT_SELL_TAX_PCT,
) -> dict[str, Any]:
    item_model_dir = Path(model_dir) / product_id
    with (item_model_dir / "metadata.json").open() as handle:
        metadata = json.load(handle)
    model_predictions = load_test_predictions(item_model_dir / "test_predictions.csv")

    test_start = int(metadata["split"]["test_start_timestamp"])
    raw_ticks = load_raw_ticks(ticks_path)
    heldout = [tick for tick in raw_ticks if tick.timestamp >= test_start]
    if not heldout:
        raise ValueError(f"No held-out ticks found for {product_id}")
    ticks = [
        Tick(
            timestamp=tick.timestamp,
            buy_price=tick.buy_price,
            sell_price=tick.sell_price,
        )
        for tick in heldout
    ]

    predictions_by_strategy = {
        "pure_market_making": ["flat"] * len(ticks),
        "momentum_following": _momentum_predictions(ticks),
        "ml_gated": [
            model_predictions.get(tick.timestamp, {"prediction": "down"})["prediction"]
            for tick in ticks
        ],
    }
    strategies = {
        strategy: _strategy_detail(
            product_id,
            ticks,
            predictions_by_strategy[strategy],
            horizon_ticks,
            sell_tax_pct,
        )
        for strategy in STRATEGY_ORDER
    }

    return {
        "product_id": product_id,
        "test_start_timestamp": ticks[0].timestamp,
        "test_end_timestamp": ticks[-1].timestamp,
        "horizon_ticks": horizon_ticks,
        "sell_tax_pct": sell_tax_pct,
        "model_diagnostics": metadata["test_metrics"],
        "model_run_id": metadata.get("mlflow_run_id"),
        "flat_band_pct": metadata["flat_band_pct"],
        "prices": [
            {
                "timestamp": tick.timestamp,
                "buy_price": tick.buy_price,
                "sell_price": tick.sell_price,
                "mid_price": (tick.buy_price + tick.sell_price) / 2.0,
            }
            for tick in ticks
        ],
        "predictions": [model_predictions[timestamp] for timestamp in sorted(model_predictions)],
        "strategies": strategies,
    }


def rank_items(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Rank only by held-out ML-gated backtest performance."""
    ordered = sorted(
        (dict(item) for item in items),
        key=lambda item: (
            -float(item["strategies"]["ml_gated"]["metrics"]["sharpe_like"]),
            -float(item["strategies"]["ml_gated"]["metrics"]["total_net_profit"]),
            float(item["strategies"]["ml_gated"]["metrics"]["max_drawdown"]),
            str(item["product_id"]),
        ),
    )
    for rank, item in enumerate(ordered, start=1):
        item["rank"] = rank
    return ordered


def _leaderboard_summary(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "rank": item["rank"],
        "product_id": item["product_id"],
        "test_start_timestamp": item["test_start_timestamp"],
        "test_end_timestamp": item["test_end_timestamp"],
        "flat_band_pct": item["flat_band_pct"],
        "model_diagnostics": item["model_diagnostics"],
        "model_run_id": item["model_run_id"],
        "strategies": {
            strategy: item["strategies"][strategy]["metrics"]
            for strategy in STRATEGY_ORDER
        },
    }


def assemble_leaderboard(
    products: Sequence[str],
    ticks_dir: str | Path,
    model_dir: str | Path,
    output_dir: str | Path,
    horizon_ticks: int = 5,
    sell_tax_pct: float = DEFAULT_SELL_TAX_PCT,
) -> list[dict[str, Any]]:
    if horizon_ticks <= 0:
        raise ValueError("horizon_ticks must be positive")
    if sell_tax_pct < 0:
        raise ValueError("sell_tax_pct must be non-negative")

    details = [
        assemble_item(
            product_id,
            Path(ticks_dir) / f"{product_id}.csv",
            model_dir,
            horizon_ticks=horizon_ticks,
            sell_tax_pct=sell_tax_pct,
        )
        for product_id in products
    ]
    ranked = rank_items(details)

    output = Path(output_dir)
    item_dir = output / "items"
    item_dir.mkdir(parents=True, exist_ok=True)
    for item in ranked:
        with (item_dir / f"{item['product_id']}.json").open("w") as handle:
            json.dump(item, handle, indent=2, sort_keys=True)
            handle.write("\n")

    summaries = [_leaderboard_summary(item) for item in ranked]
    with (output / "leaderboard.json").open("w") as handle:
        json.dump(
            {
                "ranking_basis": [
                    "ml_gated.sharpe_like desc",
                    "ml_gated.total_net_profit desc",
                    "ml_gated.max_drawdown asc",
                ],
                "horizon_ticks": horizon_ticks,
                "sell_tax_pct": sell_tax_pct,
                "items": summaries,
            },
            handle,
            indent=2,
            sort_keys=True,
        )
        handle.write("\n")

    with (output / "leaderboard.csv").open("w", newline="") as handle:
        fieldnames = [
            "rank",
            "product_id",
            "sharpe_like",
            "total_net_profit",
            "max_drawdown",
            "hit_rate",
            "fill_rate",
            "n_trades",
            "n_failed",
            "buy_and_hold",
        ]
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for item in summaries:
            metrics = item["strategies"]["ml_gated"]
            writer.writerow(
                {
                    "rank": item["rank"],
                    "product_id": item["product_id"],
                    **{name: metrics[name] for name in fieldnames[2:]},
                }
            )
    return ranked


def main() -> None:
    parser = argparse.ArgumentParser(description="Assemble the held-out item leaderboard")
    parser.add_argument("--products-file", default="data/products.json")
    parser.add_argument("--ticks-dir", default="data/ticks")
    parser.add_argument("--model-dir", default="artifacts/models")
    parser.add_argument("--output-dir", default="artifacts/leaderboard")
    parser.add_argument("--horizon-ticks", type=int, default=5)
    parser.add_argument("--sell-tax-pct", type=float, default=DEFAULT_SELL_TAX_PCT)
    args = parser.parse_args()

    ranked = assemble_leaderboard(
        load_products(args.products_file),
        args.ticks_dir,
        args.model_dir,
        args.output_dir,
        horizon_ticks=args.horizon_ticks,
        sell_tax_pct=args.sell_tax_pct,
    )
    print(f"Ranked {len(ranked)} items into {args.output_dir}")
    for item in ranked:
        metrics = item["strategies"]["ml_gated"]["metrics"]
        print(
            f"{item['rank']:>2}. {item['product_id']:<32} "
            f"sharpe={metrics['sharpe_like']:.4f} "
            f"net={metrics['total_net_profit']:.2f}"
        )


if __name__ == "__main__":
    main()
