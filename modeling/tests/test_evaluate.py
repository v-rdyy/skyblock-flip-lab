from __future__ import annotations

import pytest

from features.compute import RawTick
from modeling.evaluate import (
    WalkForwardConfig,
    _rank_products,
    _strategy_trades,
    bootstrap_mean_difference_interval,
    bootstrap_mean_interval,
    enrich_rows_without_reordering,
    materialize_gap_safe_rows,
    split_ticks_at_gaps,
    walk_forward_splits,
)


def _rows(count: int) -> list[dict]:
    return [{"product_id": "TEST", "timestamp": index} for index in range(count)]


def _ticks(timestamps: list[int]) -> list[RawTick]:
    return [RawTick("TEST", 101 + index, 100 + index, 10, 10, 1, 1, timestamp)
            for index, timestamp in enumerate(timestamps)]


def test_walk_forward_splits_expand_training_and_keep_fixed_test_windows() -> None:
    config = WalkForwardConfig(
        initial_train_rows=20,
        validation_rows=10,
        test_rows=10,
        step_rows=10,
        purge_ticks=5,
    )

    folds = walk_forward_splits(_rows(70), config)

    assert len(folds) == 3
    assert [len(fold.train) for fold in folds] == [20, 30, 40]
    assert [fold.test[0]["timestamp"] for fold in folds] == [40, 50, 60]
    assert all(len(fold.purged_train_validation) == 5 for fold in folds)
    assert all(len(fold.purged_validation_test) == 5 for fold in folds)


def test_walk_forward_rejects_duplicate_timestamps() -> None:
    rows = _rows(50)
    rows[-1]["timestamp"] = rows[-2]["timestamp"]

    with pytest.raises(ValueError, match="unique timestamps"):
        walk_forward_splits(
            rows,
            WalkForwardConfig(
                initial_train_rows=20,
                validation_rows=5,
                test_rows=5,
                step_rows=5,
            ),
        )


def test_gap_segmentation_prevents_feature_windows_crossing_outage() -> None:
    interval = 1_000
    ticks = _ticks([index * interval for index in range(30)])
    ticks.extend(_ticks([100_000 + index * interval for index in range(30)]))

    segments = split_ticks_at_gaps(ticks, max_gap_ms=2_000)
    rows = materialize_gap_safe_rows(ticks, max_gap_ms=2_000)

    assert [len(segment) for segment in segments] == [30, 30]
    first_after_gap = next(row for row in rows if row["timestamp"] == 100_000)
    assert first_after_gap["momentum_5t"] is None
    assert first_after_gap["momentum_20t"] is None


def test_bootstrap_interval_is_deterministic_and_contains_constant_mean() -> None:
    assert bootstrap_mean_interval([2.5] * 10, 100, 0.95, 42) == (2.5, 2.5)
    assert bootstrap_mean_difference_interval(
        [2.5] * 10,
        [1.0] * 10,
        100,
        0.95,
        42,
    ) == (1.5, 1.5)


def test_backtest_does_not_fill_across_a_data_gap() -> None:
    ticks = _ticks([0, 1_000, 100_000, 101_000])
    ticks = [
        RawTick("TEST", 110.0, sell, 10, 10, 1, 1, tick.timestamp)
        for tick, sell in zip(ticks, (100.0, 101.0, 90.0, 90.0))
    ]

    trades = _strategy_trades(
        ticks,
        {0: "flat"},
        start_ms=0,
        end_ms=101_000,
        config=WalkForwardConfig(
            initial_train_rows=20,
            validation_rows=5,
            test_rows=5,
            step_rows=5,
            max_gap_ms=2_000,
        ),
        sell_tax_pct=0.0125,
    )

    assert len(trades) == 1
    assert trades[0].buy_fill_tick == -1


def test_minimum_trade_filter_excludes_item_from_ranking() -> None:
    products = [
        {
            "product_id": "TOO_SMALL",
            "strategies": {
                "ml_gated": {
                    "eligible": False,
                    "sharpe_like": 99.0,
                    "total_net_profit": 99.0,
                }
            },
        },
        {
            "product_id": "ELIGIBLE",
            "strategies": {
                "ml_gated": {
                    "eligible": True,
                    "sharpe_like": 1.0,
                    "total_net_profit": 1.0,
                }
            },
        },
    ]

    _rank_products(products)

    assert products[0]["rank"] is None
    assert products[1]["rank"] == 1


def test_enrichment_cannot_filter_or_reorder_evaluation_rows() -> None:
    rows = _rows(3)

    with pytest.raises(ValueError, match="preserve product, timestamp, and order"):
        enrich_rows_without_reordering(rows, lambda values: list(reversed(values)))

    enriched = enrich_rows_without_reordering(
        rows,
        lambda values: [dict(value, event_flag=1.0) for value in values],
    )
    assert [row["event_flag"] for row in enriched] == [1.0, 1.0, 1.0]
