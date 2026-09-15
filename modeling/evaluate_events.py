"""Evaluate publication-time-safe event features against the frozen baseline."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Mapping, Sequence

from backtest.engine import DEFAULT_SELL_TAX_PCT
from features.events import EVENT_FEATURE_COLUMNS, add_event_features, load_event_calendar
from modeling.data import MODEL_FEATURES
from modeling.evaluate import WalkForwardConfig, evaluate_all
from modeling.train import ModelConfig


EVENT_MODEL_FEATURES = (*MODEL_FEATURES, *EVENT_FEATURE_COLUMNS)
FOLD_IDENTITY_FIELDS = (
    "fold",
    "train_start_timestamp",
    "train_end_timestamp",
    "validation_start_timestamp",
    "validation_end_timestamp",
    "test_start_timestamp",
    "test_end_timestamp",
    "flat_band_pct",
    "train_rows",
    "validation_rows",
    "test_rows",
)


def _products_by_id(report: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {str(product["product_id"]): product for product in report["products"]}


def assert_same_evaluation_protocol(
    baseline: Mapping[str, Any],
    event_report: Mapping[str, Any],
) -> None:
    if baseline["walk_forward_config"] != event_report["walk_forward_config"]:
        raise ValueError("event evaluation changed the walk-forward configuration")
    if baseline["model_config"] != event_report["model_config"]:
        raise ValueError("event evaluation changed the model configuration")
    if baseline["sell_tax_pct"] != event_report["sell_tax_pct"]:
        raise ValueError("event evaluation changed the sell tax")

    baseline_products = _products_by_id(baseline)
    event_products = _products_by_id(event_report)
    if baseline_products.keys() != event_products.keys():
        raise ValueError("event evaluation changed the evaluated product set")
    for product_id, baseline_product in baseline_products.items():
        event_product = event_products[product_id]
        if baseline_product["prediction_count"] != event_product["prediction_count"]:
            raise ValueError(f"{product_id} changed the held-out prediction count")
        baseline_folds = baseline_product["folds"]
        event_folds = event_product["folds"]
        if len(baseline_folds) != len(event_folds):
            raise ValueError(f"{product_id} changed the fold count")
        for baseline_fold, event_fold in zip(baseline_folds, event_folds):
            for field in FOLD_IDENTITY_FIELDS:
                if baseline_fold[field] != event_fold[field]:
                    raise ValueError(
                        f"{product_id} changed fold field {field}: "
                        f"{baseline_fold[field]!r} != {event_fold[field]!r}"
                    )
        for strategy in ("pure_market_making", "momentum_following"):
            if baseline_product["strategies"][strategy] != event_product["strategies"][strategy]:
                raise ValueError(
                    f"{product_id} changed the {strategy} baseline output"
                )


def build_baseline_comparison(
    baseline: Mapping[str, Any],
    event_report: Mapping[str, Any],
) -> dict[str, Any]:
    assert_same_evaluation_protocol(baseline, event_report)
    baseline_products = _products_by_id(baseline)
    event_products = _products_by_id(event_report)
    per_product = []
    both_eligible = []
    for product_id in sorted(baseline_products):
        baseline_product = baseline_products[product_id]
        event_product = event_products[product_id]
        baseline_ml = baseline_product["strategies"]["ml_gated"]
        event_ml = event_product["strategies"]["ml_gated"]
        plain = event_product["strategies"]["pure_market_making"]
        eligible = bool(baseline_ml["eligible"] and event_ml["eligible"])
        if eligible:
            both_eligible.append(product_id)
        per_product.append(
            {
                "product_id": product_id,
                "eligible_in_both": eligible,
                "baseline_macro_f1": baseline_product["model_metrics"]["macro_f1"],
                "event_macro_f1": event_product["model_metrics"]["macro_f1"],
                "macro_f1_difference": (
                    event_product["model_metrics"]["macro_f1"]
                    - baseline_product["model_metrics"]["macro_f1"]
                ),
                "baseline_ml_net_profit": baseline_ml["total_net_profit"],
                "event_ml_net_profit": event_ml["total_net_profit"],
                "event_minus_baseline_ml_net_profit": (
                    event_ml["total_net_profit"] - baseline_ml["total_net_profit"]
                ),
                "plain_market_making_net_profit": plain["total_net_profit"],
                "event_ml_beats_plain_market_making": (
                    event_ml["total_net_profit"] > plain["total_net_profit"]
                ),
            }
        )

    baseline_summary = baseline["summary"]
    event_summary = event_report["summary"]
    baseline_ml_total = baseline_summary["strategy_total_net_profit"]["ml_gated"]
    event_ml_total = event_summary["strategy_total_net_profit"]["ml_gated"]
    eligible_rows = [row for row in per_product if row["eligible_in_both"]]
    largest_plain_difference = max(
        eligible_rows,
        key=lambda row: abs(
            row["event_ml_net_profit"] - row["plain_market_making_net_profit"]
        ),
    )
    outlier_product = largest_plain_difference["product_id"]
    event_plain_total = event_summary["strategy_total_net_profit"][
        "pure_market_making"
    ]
    event_without_outlier = sum(
        row["event_ml_net_profit"] for row in eligible_rows
        if row["product_id"] != outlier_product
    )
    plain_without_outlier = sum(
        row["plain_market_making_net_profit"] for row in eligible_rows
        if row["product_id"] != outlier_product
    )
    event_model_wins = sum(
        row["event_ml_net_profit"] > row["baseline_ml_net_profit"]
        for row in eligible_rows
    )
    event_model_losses = sum(
        row["event_ml_net_profit"] < row["baseline_ml_net_profit"]
        for row in eligible_rows
    )
    return {
        "protocol_checks": {
            "same_walk_forward_config": True,
            "same_model_config": True,
            "same_sell_tax": True,
            "same_products": True,
            "same_fold_boundaries_and_thresholds": True,
            "same_plain_and_momentum_outputs": True,
        },
        "eligible_in_both": len(both_eligible),
        "baseline_macro_f1": baseline_summary["model_metrics"]["macro_f1"],
        "event_macro_f1": event_summary["model_metrics"]["macro_f1"],
        "macro_f1_difference": (
            event_summary["model_metrics"]["macro_f1"]
            - baseline_summary["model_metrics"]["macro_f1"]
        ),
        "baseline_accuracy": baseline_summary["model_metrics"]["accuracy"],
        "event_accuracy": event_summary["model_metrics"]["accuracy"],
        "accuracy_difference": (
            event_summary["model_metrics"]["accuracy"]
            - baseline_summary["model_metrics"]["accuracy"]
        ),
        "baseline_ml_beats_plain_market_making": baseline_summary[
            "ml_beats_plain_market_making"
        ],
        "event_ml_beats_plain_market_making": event_summary[
            "ml_beats_plain_market_making"
        ],
        "baseline_ml_total_net_profit": baseline_ml_total,
        "event_ml_total_net_profit": event_ml_total,
        "event_minus_baseline_ml_total_net_profit": event_ml_total - baseline_ml_total,
        "event_ml_minus_plain_total_net_profit": event_ml_total - event_plain_total,
        "largest_absolute_ml_vs_plain_product": outlier_product,
        "largest_product_ml_minus_plain_net_profit": (
            largest_plain_difference["event_ml_net_profit"]
            - largest_plain_difference["plain_market_making_net_profit"]
        ),
        "event_ml_minus_plain_excluding_largest_product": (
            event_without_outlier - plain_without_outlier
        ),
        "event_model_beats_baseline_model": event_model_wins,
        "event_model_loses_to_baseline_model": event_model_losses,
        "event_model_ties_baseline_model": (
            len(eligible_rows) - event_model_wins - event_model_losses
        ),
        "per_product": per_product,
    }


def write_markdown_report(
    path: str | Path,
    report: Mapping[str, Any],
    events_path: str | Path,
) -> None:
    comparison = report["comparison_to_baseline"]
    summary = report["summary"]
    baseline_plain_wins = comparison["baseline_ml_beats_plain_market_making"]
    event_plain_wins = comparison["event_ml_beats_plain_market_making"]
    eligible = summary["eligible_products"]
    pnl_delta = comparison["event_minus_baseline_ml_total_net_profit"]
    conclusion = (
        "Event features improved the aggregate ML-gated result."
        if pnl_delta > 0 and event_plain_wins > baseline_plain_wins
        else "Event features did not establish a stronger economic result."
    )
    lines = [
        "# Event Feature Evaluation",
        "",
        "## Result",
        "",
        conclusion,
        "",
        "| Metric | Seven-feature baseline | With event features | Difference |",
        "| --- | ---: | ---: | ---: |",
        (
            f"| Macro-F1 | {comparison['baseline_macro_f1']:.4f} | "
            f"{comparison['event_macro_f1']:.4f} | "
            f"{comparison['macro_f1_difference']:+.4f} |"
        ),
        (
            f"| Accuracy | {comparison['baseline_accuracy']:.4f} | "
            f"{comparison['event_accuracy']:.4f} | "
            f"{comparison['accuracy_difference']:+.4f} |"
        ),
        (
            f"| Items beating plain market making | {baseline_plain_wins}/{eligible} | "
            f"{event_plain_wins}/{eligible} | {event_plain_wins - baseline_plain_wins:+d} |"
        ),
        (
            f"| Aggregate ML-gated net P&L (one unit per entry) | "
            f"{comparison['baseline_ml_total_net_profit']:,.2f} | "
            f"{comparison['event_ml_total_net_profit']:,.2f} | {pnl_delta:+,.2f} |"
        ),
        "",
        (
            f"The event model beat the seven-feature model on "
            f"{comparison['event_model_beats_baseline_model']}/"
            f"{comparison['eligible_in_both']} jointly eligible products and lost on "
            f"{comparison['event_model_loses_to_baseline_model']}/"
            f"{comparison['eligible_in_both']}; the remaining "
            f"{comparison['event_model_ties_baseline_model']} tied."
        ),
        (
            f"Against plain market making, {summary['ml_significantly_beats_plain_market_making']} "
            f"items had a positive 95% bootstrap interval and "
            f"{summary['ml_significantly_loses_to_plain_market_making']} had a negative interval."
        ),
        (
            f"The aggregate event-model advantage over plain market making was "
            f"{comparison['event_ml_minus_plain_total_net_profit']:+,.2f}, but "
            f"{comparison['largest_absolute_ml_vs_plain_product']} alone contributed "
            f"{comparison['largest_product_ml_minus_plain_net_profit']:+,.2f}. Excluding "
            f"that single largest absolute contribution, the event model trailed plain "
            f"market making by "
            f"{comparison['event_ml_minus_plain_excluding_largest_product']:+,.2f}."
        ),
        "",
        "## Controlled Comparison",
        "",
        (
            "The event run uses the exact Step 2 products, chronological folds, purge, "
            "five-tick labels, train-only flat thresholds, LightGBM settings, sell tax, "
            "minimum 30-trade filter, and bootstrap settings. The runner rejects the "
            "report unless fold boundaries, thresholds, plain market making, and momentum "
            "outputs are identical."
        ),
        "",
        "Event features are visible only when `published_at <= row timestamp`. An event "
        "that was effective but not yet public cannot affect the row.",
        "",
        "## Per Product",
        "",
        "| Product | Baseline F1 | Event F1 | F1 delta | Baseline ML P&L | Event ML P&L | Plain MM P&L |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in comparison["per_product"]:
        lines.append(
            f"| {row['product_id']} | {row['baseline_macro_f1']:.4f} | "
            f"{row['event_macro_f1']:.4f} | {row['macro_f1_difference']:+.4f} | "
            f"{row['baseline_ml_net_profit']:,.2f} | {row['event_ml_net_profit']:,.2f} | "
            f"{row['plain_market_making_net_profit']:,.2f} |"
        )

    with Path(events_path).open() as handle:
        calendar = json.load(handle)
    lines.extend(["", "## Versioned Sources", ""])
    for event in calendar["events"]:
        lines.append(
            f"- [{event['source_title']}]({event['source_url']}): "
            f"{event['name']} (`{event['published_at']}`)."
        )
    lines.extend(
        [
            "",
            "## Limitations",
            "",
            "The experiment still uses Coflnet two-hour aggregates rather than native "
            "20-second ticks. The calendar is deliberately small and source-constrained, "
            "and product impact mappings are plausible hypotheses rather than proof of "
            "causal exposure.",
            "",
        ]
    )
    Path(path).write_text("\n".join(lines))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticks-dir", default="data/evaluation-ticks")
    parser.add_argument("--products-file", default="data/products.json")
    parser.add_argument("--events-file", default="data/events.json")
    parser.add_argument("--baseline-report", default="reports/baseline_7feature.json")
    parser.add_argument("--output-dir", default="artifacts/evaluation/events")
    parser.add_argument("--report-path", default="reports/event_features.json")
    parser.add_argument("--markdown-path", default="reports/event_features.md")
    args = parser.parse_args()

    with Path(args.products_file).open() as handle:
        products = json.load(handle)
    with Path(args.baseline_report).open() as handle:
        baseline = json.load(handle)
    if not isinstance(products, list) or not all(isinstance(value, str) for value in products):
        raise SystemExit("--products-file must contain a JSON array of product IDs")
    events = load_event_calendar(args.events_file, products)
    config = WalkForwardConfig(**baseline["walk_forward_config"])
    model_config = ModelConfig(max_label_gap_ms=config.max_gap_ms)
    if baseline["model_config"]["lightgbm_params"] != model_config.lightgbm_params():
        raise SystemExit("baseline model parameters do not match the current locked config")
    if baseline["model_config"]["num_boost_round"] != model_config.num_boost_round:
        raise SystemExit("baseline boosting rounds do not match the current locked config")
    if baseline["model_config"]["early_stopping_rounds"] != model_config.early_stopping_rounds:
        raise SystemExit("baseline early stopping does not match the current locked config")
    if baseline["sell_tax_pct"] != DEFAULT_SELL_TAX_PCT:
        raise SystemExit("baseline sell tax does not match the locked default")

    report = evaluate_all(
        args.ticks_dir,
        products,
        args.output_dir,
        args.report_path,
        config=config,
        model_config=model_config,
        sell_tax_pct=baseline["sell_tax_pct"],
        feature_columns=EVENT_MODEL_FEATURES,
        row_enricher=lambda rows: add_event_features(rows, events),
        experiment="coflnet_long_history_event_features",
        methodology_note=(
            "The locked seven features plus publication-time-safe event features, "
            "evaluated with the exact Step 2 protocol and two-hour aggregate bars."
        ),
    )
    report["event_calendar"] = {
        "path": str(args.events_file),
        "event_count": len(events),
        "causal_rule": "published_at_ms <= feature row timestamp",
    }
    report["comparison_to_baseline"] = build_baseline_comparison(baseline, report)
    with Path(args.report_path).open("w") as handle:
        json.dump(report, handle, indent=2, sort_keys=True)
        handle.write("\n")
    write_markdown_report(args.markdown_path, report, args.events_file)

    comparison = report["comparison_to_baseline"]
    print(
        f"macro-F1={report['summary']['model_metrics']['macro_f1']:.4f} "
        f"accuracy={report['summary']['model_metrics']['accuracy']:.4f} "
        f"ML beat plain MM on {report['summary']['ml_beats_plain_market_making']}/"
        f"{report['summary']['eligible_products']} eligible products; "
        f"F1 delta={comparison['macro_f1_difference']:+.4f}"
    )


if __name__ == "__main__":
    main()
