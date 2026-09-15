"""Walk-forward evaluation for the locked seven-feature baseline."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from backtest.engine import DEFAULT_SELL_TAX_PCT, Tick, Trade
from backtest.metrics import buy_and_hold_return, compute_leaderboard_row
from backtest.runner import run_backtest
from features.backfill import compute_rows, load_raw_ticks
from features.compute import RawTick
from modeling.data import (
    INDEX_TO_LABEL,
    MODEL_FEATURES,
    fit_flat_band_pct,
    relabel_rows,
    rows_to_matrix,
)
from modeling.metrics import classification_metrics
from modeling.train import LightGBMBackend, ModelConfig


STRATEGIES = ("pure_market_making", "momentum_following", "ml_gated")
RowEnricher = Callable[
    [Sequence[Mapping[str, Any]]],
    list[dict[str, Any]],
]


@dataclass(frozen=True)
class WalkForwardConfig:
    initial_train_rows: int = 360
    validation_rows: int = 84
    test_rows: int = 84
    step_rows: int = 84
    purge_ticks: int = 5
    horizon_ticks: int = 5
    max_gap_ms: int = 3 * 60 * 60 * 1_000
    min_trades: int = 30
    bootstrap_samples: int = 2_000
    confidence_level: float = 0.95
    seed: int = 42

    def __post_init__(self) -> None:
        positive = (
            self.initial_train_rows,
            self.validation_rows,
            self.test_rows,
            self.step_rows,
            self.horizon_ticks,
            self.max_gap_ms,
            self.min_trades,
            self.bootstrap_samples,
        )
        if any(value <= 0 for value in positive):
            raise ValueError("walk-forward sizes, gaps, trades, and samples must be positive")
        if self.purge_ticks < self.horizon_ticks:
            raise ValueError("purge_ticks must cover the forward label horizon")
        if not 0.0 < self.confidence_level < 1.0:
            raise ValueError("confidence_level must be between zero and one")


@dataclass(frozen=True)
class WalkForwardFold:
    fold: int
    train: list[dict[str, Any]]
    validation: list[dict[str, Any]]
    test: list[dict[str, Any]]
    purged_train_validation: list[dict[str, Any]]
    purged_validation_test: list[dict[str, Any]]


def walk_forward_splits(
    rows: Sequence[Mapping[str, Any]],
    config: WalkForwardConfig,
) -> list[WalkForwardFold]:
    ordered = [dict(row) for row in sorted(rows, key=lambda row: int(row["timestamp"]))]
    timestamps = [int(row["timestamp"]) for row in ordered]
    if len(timestamps) != len(set(timestamps)):
        raise ValueError("feature rows must have unique timestamps per product")
    if len({str(row["product_id"]) for row in ordered}) != 1:
        raise ValueError("walk-forward rows must belong to exactly one product")

    folds: list[WalkForwardFold] = []
    test_start = (
        config.initial_train_rows
        + config.purge_ticks
        + config.validation_rows
        + config.purge_ticks
    )
    fold_number = 1
    while test_start + config.test_rows <= len(ordered):
        validation_stop = test_start - config.purge_ticks
        validation_start = validation_stop - config.validation_rows
        train_stop = validation_start - config.purge_ticks
        folds.append(
            WalkForwardFold(
                fold=fold_number,
                train=ordered[:train_stop],
                purged_train_validation=ordered[train_stop:validation_start],
                validation=ordered[validation_start:validation_stop],
                purged_validation_test=ordered[validation_stop:test_start],
                test=ordered[test_start : test_start + config.test_rows],
            )
        )
        fold_number += 1
        test_start += config.step_rows
    if not folds:
        raise ValueError("dataset is too small for one complete walk-forward fold")
    return folds


def split_ticks_at_gaps(
    ticks: Sequence[RawTick],
    max_gap_ms: int,
) -> list[list[RawTick]]:
    if max_gap_ms <= 0:
        raise ValueError("max_gap_ms must be positive")
    ordered = sorted(ticks, key=lambda tick: tick.timestamp)
    segments: list[list[RawTick]] = []
    for tick in ordered:
        if not segments or tick.timestamp - segments[-1][-1].timestamp > max_gap_ms:
            segments.append([tick])
        else:
            segments[-1].append(tick)
    return segments


def materialize_gap_safe_rows(
    ticks: Sequence[RawTick],
    max_gap_ms: int,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for segment in split_ticks_at_gaps(ticks, max_gap_ms):
        rows.extend(compute_rows(segment, flat_band_pct=0.0, max_gap_ms=max_gap_ms))
    return rows


def enrich_rows_without_reordering(
    rows: Sequence[Mapping[str, Any]],
    row_enricher: RowEnricher | None,
) -> list[dict[str, Any]]:
    original = [dict(row) for row in rows]
    if row_enricher is None:
        return original
    enriched = row_enricher(original)
    original_keys = [
        (str(row["product_id"]), int(row["timestamp"])) for row in original
    ]
    enriched_keys = [
        (str(row["product_id"]), int(row["timestamp"])) for row in enriched
    ]
    if enriched_keys != original_keys:
        raise ValueError("row enrichment must preserve product, timestamp, and order")
    return [dict(row) for row in enriched]


def bootstrap_mean_interval(
    values: Sequence[float],
    samples: int,
    confidence_level: float,
    seed: int,
) -> tuple[float, float]:
    if samples <= 0:
        raise ValueError("samples must be positive")
    if not 0.0 < confidence_level < 1.0:
        raise ValueError("confidence_level must be between zero and one")
    if not values:
        return 0.0, 0.0
    rng = random.Random(seed)
    count = len(values)
    means = sorted(
        sum(values[rng.randrange(count)] for _ in range(count)) / count
        for _ in range(samples)
    )
    alpha = (1.0 - confidence_level) / 2.0
    low_index = max(0, min(int(alpha * samples), samples - 1))
    high_index = max(0, min(int((1.0 - alpha) * samples) - 1, samples - 1))
    return means[low_index], means[high_index]


def bootstrap_mean_difference_interval(
    left: Sequence[float],
    right: Sequence[float],
    samples: int,
    confidence_level: float,
    seed: int,
) -> tuple[float, float]:
    if not left or not right:
        return 0.0, 0.0
    if samples <= 0:
        raise ValueError("samples must be positive")
    if not 0.0 < confidence_level < 1.0:
        raise ValueError("confidence_level must be between zero and one")
    rng = random.Random(seed)
    differences = []
    for _ in range(samples):
        left_mean = sum(left[rng.randrange(len(left))] for _ in left) / len(left)
        right_mean = sum(right[rng.randrange(len(right))] for _ in right) / len(right)
        differences.append(left_mean - right_mean)
    differences.sort()
    alpha = (1.0 - confidence_level) / 2.0
    low_index = max(0, min(int(alpha * samples), samples - 1))
    high_index = max(0, min(int((1.0 - alpha) * samples) - 1, samples - 1))
    return differences[low_index], differences[high_index]


def _stable_seed(base_seed: int, *parts: str) -> int:
    digest = hashlib.sha256("\0".join(parts).encode("utf-8")).digest()
    return base_seed + int.from_bytes(digest[:4], "big")


def _strategy_trades(
    raw_ticks: Sequence[RawTick],
    eligible_predictions: Mapping[int, str],
    start_ms: int,
    end_ms: int,
    config: WalkForwardConfig,
    sell_tax_pct: float,
) -> list[Trade]:
    selected = [tick for tick in raw_ticks if start_ms <= tick.timestamp <= end_ms]
    trades: list[Trade] = []
    for segment in split_ticks_at_gaps(selected, config.max_gap_ms):
        engine_ticks = [
            Tick(
                timestamp=tick.timestamp,
                buy_price=tick.buy_price,
                sell_price=tick.sell_price,
            )
            for tick in segment
        ]
        predictions = [
            eligible_predictions.get(tick.timestamp, "down") for tick in segment
        ]
        trades.extend(
            run_backtest(
                engine_ticks,
                predictions,
                config.horizon_ticks,
                sell_tax_pct,
            )
        )
    return trades


def _strategy_metrics(
    product_id: str,
    strategy: str,
    trades: Sequence[Trade],
    fold_buy_and_hold: float,
    config: WalkForwardConfig,
) -> dict[str, Any]:
    metrics = compute_leaderboard_row(product_id, trades, 0.0, 0.0, 0.0)
    metrics["buy_and_hold"] = fold_buy_and_hold
    returns = [trade.net_profit for trade in trades]
    low, high = bootstrap_mean_interval(
        returns,
        config.bootstrap_samples,
        config.confidence_level,
        _stable_seed(config.seed, product_id, strategy),
    )
    metrics["mean_net_profit_per_trade"] = (
        sum(returns) / len(returns) if returns else 0.0
    )
    metrics["mean_net_profit_ci_low"] = low
    metrics["mean_net_profit_ci_high"] = high
    normalized_returns = [
        trade.net_profit / trade.buy_fill_price
        if trade.filled and trade.buy_fill_price > 0
        else 0.0
        for trade in trades
    ]
    return_low, return_high = bootstrap_mean_interval(
        normalized_returns,
        config.bootstrap_samples,
        config.confidence_level,
        _stable_seed(config.seed, product_id, strategy, "normalized_return"),
    )
    metrics["mean_return"] = (
        sum(normalized_returns) / len(normalized_returns)
        if normalized_returns
        else 0.0
    )
    metrics["mean_return_ci_low"] = return_low
    metrics["mean_return_ci_high"] = return_high
    metrics["confidence_level"] = config.confidence_level
    metrics["eligible"] = metrics["n_trades"] >= config.min_trades
    metrics["minimum_trades"] = config.min_trades
    return metrics


def evaluate_product(
    product_id: str,
    ticks: Sequence[RawTick],
    output_dir: str | Path,
    config: WalkForwardConfig,
    model_config: ModelConfig,
    sell_tax_pct: float = DEFAULT_SELL_TAX_PCT,
    feature_columns: Sequence[str] = MODEL_FEATURES,
    row_enricher: RowEnricher | None = None,
) -> dict[str, Any]:
    rows = enrich_rows_without_reordering(
        materialize_gap_safe_rows(ticks, config.max_gap_ms),
        row_enricher,
    )
    folds = walk_forward_splits(rows, config)
    backend = LightGBMBackend(feature_names=feature_columns)
    all_actual: list[int] = []
    all_probabilities: list[list[float]] = []
    all_majority_probabilities: list[list[float]] = []
    strategy_trades: dict[str, list[Trade]] = {strategy: [] for strategy in STRATEGIES}
    fold_buy_and_hold = 0.0
    fold_reports: list[dict[str, Any]] = []
    item_output = Path(output_dir) / "models" / product_id
    item_output.mkdir(parents=True, exist_ok=True)

    for fold in folds:
        threshold = fit_flat_band_pct(
            fold.train,
            quantile=model_config.flat_band_quantile,
            horizon_ticks=config.horizon_ticks,
            max_gap_ms=config.max_gap_ms,
        )
        train_rows = relabel_rows(
            fold.train,
            threshold,
            horizon_ticks=config.horizon_ticks,
            max_gap_ms=config.max_gap_ms,
        )
        validation_rows = relabel_rows(
            fold.validation,
            threshold,
            horizon_ticks=config.horizon_ticks,
            max_gap_ms=config.max_gap_ms,
        )
        test_rows = relabel_rows(
            fold.test,
            threshold,
            horizon_ticks=config.horizon_ticks,
            max_gap_ms=config.max_gap_ms,
        )
        train_x, train_y = rows_to_matrix(train_rows, feature_columns)
        validation_x, validation_y = rows_to_matrix(validation_rows, feature_columns)
        test_x, test_y = rows_to_matrix(test_rows, feature_columns)
        if len(set(train_y)) != 3:
            raise ValueError(
                f"{product_id} fold {fold.fold} training data lacks a class: "
                f"{sorted(set(train_y))}"
            )
        model = backend.fit(train_x, train_y, validation_x, validation_y, model_config)
        probabilities = backend.predict(model, test_x)
        backend.save(model, item_output / f"fold_{fold.fold}.txt")
        predicted = [max(range(len(row)), key=lambda index: row[index]) for row in probabilities]

        majority_class = max(range(3), key=lambda label: train_y.count(label))
        majority_probabilities = [
            [1.0 if label == majority_class else 0.0 for label in range(3)]
            for _ in test_y
        ]
        all_actual.extend(test_y)
        all_probabilities.extend(probabilities)
        all_majority_probabilities.extend(majority_probabilities)

        ml_predictions = {
            int(row["timestamp"]): INDEX_TO_LABEL[label]
            for row, label in zip(test_rows, predicted)
        }
        pure_predictions = {int(row["timestamp"]): "flat" for row in test_rows}
        momentum_predictions = {
            int(row["timestamp"]): (
                "up" if float(row["momentum_5t"] or 0.0) > 0 else "down"
            )
            for row in test_rows
        }
        predictions_by_strategy = {
            "pure_market_making": pure_predictions,
            "momentum_following": momentum_predictions,
            "ml_gated": ml_predictions,
        }
        test_start = int(fold.test[0]["timestamp"])
        test_end = int(fold.test[-1]["timestamp"])
        fold_ticks = [tick for tick in ticks if test_start <= tick.timestamp <= test_end]
        fold_buy_and_hold += buy_and_hold_return(
            fold_ticks[0].buy_price,
            fold_ticks[-1].sell_price,
            sell_tax_pct,
        )
        fold_trade_counts: dict[str, int] = {}
        for strategy, strategy_predictions in predictions_by_strategy.items():
            trades = _strategy_trades(
                ticks,
                strategy_predictions,
                test_start,
                test_end,
                config,
                sell_tax_pct,
            )
            strategy_trades[strategy].extend(trades)
            fold_trade_counts[strategy] = len(trades)

        fold_reports.append(
            {
                "fold": fold.fold,
                "train_start_timestamp": int(train_rows[0]["timestamp"]),
                "train_end_timestamp": int(train_rows[-1]["timestamp"]),
                "validation_start_timestamp": int(validation_rows[0]["timestamp"]),
                "validation_end_timestamp": int(validation_rows[-1]["timestamp"]),
                "test_start_timestamp": int(test_rows[0]["timestamp"]),
                "test_end_timestamp": int(test_rows[-1]["timestamp"]),
                "flat_band_pct": threshold,
                "train_rows": len(train_rows),
                "validation_rows": len(validation_rows),
                "test_rows": len(test_rows),
                "model_metrics": classification_metrics(test_y, probabilities),
                "majority_class": INDEX_TO_LABEL[majority_class],
                "trade_counts": fold_trade_counts,
            }
        )

    strategies = {
        strategy: _strategy_metrics(
            product_id,
            strategy,
            trades,
            fold_buy_and_hold,
            config,
        )
        for strategy, trades in strategy_trades.items()
    }
    comparisons: dict[str, dict[str, float | bool]] = {}
    ml_returns = [
        trade.net_profit / trade.buy_fill_price
        if trade.filled and trade.buy_fill_price > 0
        else 0.0
        for trade in strategy_trades["ml_gated"]
    ]
    for baseline in ("pure_market_making", "momentum_following"):
        baseline_returns = [
            trade.net_profit / trade.buy_fill_price
            if trade.filled and trade.buy_fill_price > 0
            else 0.0
            for trade in strategy_trades[baseline]
        ]
        low, high = bootstrap_mean_difference_interval(
            ml_returns,
            baseline_returns,
            config.bootstrap_samples,
            config.confidence_level,
            _stable_seed(config.seed, product_id, "ml_gated", baseline),
        )
        comparison = {
            "total_net_profit_difference": (
                float(strategies["ml_gated"]["total_net_profit"])
                - float(strategies[baseline]["total_net_profit"])
            ),
            "mean_return_difference": (
                float(strategies["ml_gated"]["mean_return"])
                - float(strategies[baseline]["mean_return"])
            ),
            "mean_return_difference_ci_low": low,
            "mean_return_difference_ci_high": high,
            "statistically_positive": low > 0.0,
            "statistically_negative": high < 0.0,
        }
        comparisons[f"ml_vs_{baseline}"] = comparison
    return {
        "product_id": product_id,
        "features": list(feature_columns),
        "fold_count": len(folds),
        "prediction_count": len(all_actual),
        "model_metrics": classification_metrics(all_actual, all_probabilities),
        "majority_baseline_metrics": classification_metrics(
            all_actual, all_majority_probabilities
        ),
        "folds": fold_reports,
        "strategies": strategies,
        "comparisons": comparisons,
        "_actual": all_actual,
        "_probabilities": all_probabilities,
        "_majority_probabilities": all_majority_probabilities,
    }


def _rank_products(products: Sequence[dict[str, Any]]) -> None:
    eligible = [
        product
        for product in products
        if product["strategies"]["ml_gated"]["eligible"]
    ]
    eligible.sort(
        key=lambda product: (
            -float(product["strategies"]["ml_gated"]["sharpe_like"]),
            -float(product["strategies"]["ml_gated"]["total_net_profit"]),
            str(product["product_id"]),
        )
    )
    ranks = {product["product_id"]: index for index, product in enumerate(eligible, 1)}
    for product in products:
        product["rank"] = ranks.get(product["product_id"])


def evaluate_all(
    ticks_dir: str | Path,
    products: Sequence[str],
    output_dir: str | Path,
    report_path: str | Path,
    config: WalkForwardConfig | None = None,
    model_config: ModelConfig | None = None,
    sell_tax_pct: float = DEFAULT_SELL_TAX_PCT,
    feature_columns: Sequence[str] = MODEL_FEATURES,
    row_enricher: RowEnricher | None = None,
    experiment: str = "coflnet_long_history_seven_feature_baseline",
    methodology_note: str = (
        "Unchanged seven features and LightGBM approach on fixed two-hour "
        "aggregate bars; results are not directly comparable to a 20-second horizon."
    ),
) -> dict[str, Any]:
    config = config or WalkForwardConfig()
    model_config = model_config or ModelConfig(max_label_gap_ms=config.max_gap_ms)
    output_dir = Path(output_dir)
    product_reports: list[dict[str, Any]] = []
    overall_actual: list[int] = []
    overall_probabilities: list[list[float]] = []
    overall_majority_probabilities: list[list[float]] = []
    for index, product_id in enumerate(products, start=1):
        print(f"[{index}/{len(products)}] evaluating {product_id}", flush=True)
        ticks = load_raw_ticks(Path(ticks_dir) / f"{product_id}.csv")
        product = evaluate_product(
            product_id,
            ticks,
            output_dir,
            config,
            model_config,
            sell_tax_pct,
            feature_columns,
            row_enricher,
        )
        overall_actual.extend(product.pop("_actual"))
        overall_probabilities.extend(product.pop("_probabilities"))
        overall_majority_probabilities.extend(product.pop("_majority_probabilities"))
        product_reports.append(product)

    _rank_products(product_reports)
    eligible = [
        product
        for product in product_reports
        if product["strategies"]["ml_gated"]["eligible"]
    ]
    summary = {
        "products": len(product_reports),
        "eligible_products": len(eligible),
        "prediction_count": len(overall_actual),
        "model_metrics": classification_metrics(overall_actual, overall_probabilities),
        "majority_baseline_metrics": classification_metrics(
            overall_actual, overall_majority_probabilities
        ),
        "ml_beats_plain_market_making": sum(
            product["strategies"]["ml_gated"]["total_net_profit"]
            > product["strategies"]["pure_market_making"]["total_net_profit"]
            for product in eligible
        ),
        "ml_beats_momentum": sum(
            product["strategies"]["ml_gated"]["total_net_profit"]
            > product["strategies"]["momentum_following"]["total_net_profit"]
            for product in eligible
        ),
        "ml_significantly_beats_plain_market_making": sum(
            product["comparisons"]["ml_vs_pure_market_making"]["statistically_positive"]
            for product in eligible
        ),
        "ml_significantly_loses_to_plain_market_making": sum(
            product["comparisons"]["ml_vs_pure_market_making"]["statistically_negative"]
            for product in eligible
        ),
        "strategy_total_net_profit": {
            strategy: sum(
                product["strategies"][strategy]["total_net_profit"]
                for product in eligible
            )
            for strategy in STRATEGIES
        },
    }
    report = {
        "experiment": experiment,
        "methodology_note": methodology_note,
        "feature_columns": list(feature_columns),
        "walk_forward_config": asdict(config),
        "model_config": {
            "backend": "LightGBM",
            "flat_band_quantile": model_config.flat_band_quantile,
            "lightgbm_params": model_config.lightgbm_params(),
            "num_boost_round": model_config.num_boost_round,
            "early_stopping_rounds": model_config.early_stopping_rounds,
        },
        "sell_tax_pct": sell_tax_pct,
        "summary": summary,
        "products": sorted(
            product_reports,
            key=lambda product: (
                product["rank"] is None,
                product["rank"] or 10**9,
                product["product_id"],
            ),
        ),
    }
    report_path = Path(report_path)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open("w") as handle:
        json.dump(report, handle, indent=2, sort_keys=True)
        handle.write("\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticks-dir", default="data/evaluation-ticks")
    parser.add_argument("--products-file", default="data/products.json")
    parser.add_argument("--output-dir", default="artifacts/evaluation/baseline")
    parser.add_argument("--report-path", default="reports/baseline_7feature.json")
    parser.add_argument("--sell-tax-pct", type=float, default=DEFAULT_SELL_TAX_PCT)
    parser.add_argument("--min-trades", type=int, default=30)
    args = parser.parse_args()
    if args.sell_tax_pct < 0:
        raise SystemExit("--sell-tax-pct must be non-negative")

    with open(args.products_file) as handle:
        products = json.load(handle)
    if not isinstance(products, list) or not all(isinstance(value, str) for value in products):
        raise SystemExit("--products-file must contain a JSON array of product IDs")
    config = WalkForwardConfig(min_trades=args.min_trades)
    report = evaluate_all(
        args.ticks_dir,
        products,
        args.output_dir,
        args.report_path,
        config=config,
        sell_tax_pct=args.sell_tax_pct,
    )
    summary = report["summary"]
    print(
        f"macro-F1={summary['model_metrics']['macro_f1']:.4f} "
        f"accuracy={summary['model_metrics']['accuracy']:.4f} "
        f"ML beat plain MM on {summary['ml_beats_plain_market_making']}/"
        f"{summary['eligible_products']} eligible products"
    )


if __name__ == "__main__":
    main()
