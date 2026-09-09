import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from backtest.engine import Tick
from leaderboard.assemble import (
    STRATEGY_ORDER,
    _momentum_predictions,
    assemble_item,
    rank_items,
)


def test_momentum_strategy_uses_only_backward_prices():
    ticks = [Tick(idx, 101.0 + idx, 99.0 + idx) for idx in range(8)]

    predictions = _momentum_predictions(ticks, window=5)

    assert predictions[:5] == ["down"] * 5
    assert predictions[5:] == ["up"] * 3


def _rankable(product_id, sharpe, profit, drawdown, model_accuracy):
    return {
        "product_id": product_id,
        "model_diagnostics": {"accuracy": model_accuracy},
        "strategies": {
            "ml_gated": {
                "metrics": {
                    "sharpe_like": sharpe,
                    "total_net_profit": profit,
                    "max_drawdown": drawdown,
                }
            }
        },
    }


def test_ranking_uses_backtest_performance_not_model_accuracy():
    high_accuracy = _rankable("HIGH_ACCURACY", 0.1, 100.0, 5.0, 0.99)
    high_sharpe = _rankable("HIGH_SHARPE", 0.5, 1.0, 20.0, 0.10)

    ranked = rank_items([high_accuracy, high_sharpe])

    assert [item["product_id"] for item in ranked] == ["HIGH_SHARPE", "HIGH_ACCURACY"]


def _write_item_fixture(root, product_id="ITEM_A"):
    ticks_path = root / f"{product_id}.csv"
    fields = (
        "product_id",
        "buy_price",
        "sell_price",
        "buy_volume",
        "sell_volume",
        "buy_orders",
        "sell_orders",
        "timestamp",
    )
    with ticks_path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for idx in range(30):
            writer.writerow(
                {
                    "product_id": product_id,
                    "buy_price": 101.0 + idx,
                    "sell_price": 99.0 + idx,
                    "buy_volume": 1_000,
                    "sell_volume": 900,
                    "buy_orders": 50,
                    "sell_orders": 45,
                    "timestamp": 1_700_000_000_000 + idx * 20_000,
                }
            )

    model_dir = root / "models" / product_id
    model_dir.mkdir(parents=True)
    test_start = 1_700_000_000_000 + 15 * 20_000
    (model_dir / "metadata.json").write_text(
        json.dumps(
            {
                "split": {"test_start_timestamp": test_start},
                "test_metrics": {"accuracy": 0.5, "macro_f1": 0.4, "log_loss": 1.0},
                "mlflow_run_id": "run-1",
                "flat_band_pct": 0.001,
            }
        )
    )
    with (model_dir / "test_predictions.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=(
                "product_id",
                "timestamp",
                "actual_label",
                "prediction",
                "confidence",
                "prob_down",
                "prob_flat",
                "prob_up",
            ),
        )
        writer.writeheader()
        for idx in range(15, 25):
            writer.writerow(
                {
                    "product_id": product_id,
                    "timestamp": 1_700_000_000_000 + idx * 20_000,
                    "actual_label": "up",
                    "prediction": "up",
                    "confidence": 0.8,
                    "prob_down": 0.1,
                    "prob_flat": 0.1,
                    "prob_up": 0.8,
                }
            )
    return ticks_path, root / "models", test_start


def test_assemble_item_uses_heldout_ticks_and_three_locked_strategies(tmp_path):
    ticks_path, model_dir, test_start = _write_item_fixture(tmp_path)

    item = assemble_item("ITEM_A", ticks_path, model_dir, horizon_ticks=5)

    assert tuple(item["strategies"]) == STRATEGY_ORDER
    assert item["prices"][0]["timestamp"] == test_start
    assert all(point["timestamp"] >= test_start for point in item["prices"])
    assert item["sell_tax_pct"] == 0.0125
