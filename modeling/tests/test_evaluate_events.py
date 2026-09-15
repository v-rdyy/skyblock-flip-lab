from __future__ import annotations

from copy import deepcopy

import pytest

from modeling.evaluate_events import (
    assert_same_evaluation_protocol,
    build_baseline_comparison,
)


def _report() -> dict:
    strategies = {
        "pure_market_making": {"eligible": True, "total_net_profit": 10.0},
        "momentum_following": {"eligible": True, "total_net_profit": 2.0},
        "ml_gated": {"eligible": True, "total_net_profit": 12.0},
    }
    return {
        "walk_forward_config": {"min_trades": 30},
        "model_config": {"backend": "LightGBM"},
        "sell_tax_pct": 0.0125,
        "summary": {
            "model_metrics": {"macro_f1": 0.4, "accuracy": 0.5},
            "ml_beats_plain_market_making": 1,
            "strategy_total_net_profit": {
                "ml_gated": 12.0,
                "pure_market_making": 10.0,
            },
        },
        "products": [
            {
                "product_id": "TEST",
                "prediction_count": 20,
                "model_metrics": {"macro_f1": 0.4},
                "folds": [
                    {
                        "fold": 1,
                        "train_start_timestamp": 1,
                        "train_end_timestamp": 2,
                        "validation_start_timestamp": 3,
                        "validation_end_timestamp": 4,
                        "test_start_timestamp": 5,
                        "test_end_timestamp": 6,
                        "flat_band_pct": 0.01,
                        "train_rows": 10,
                        "validation_rows": 5,
                        "test_rows": 5,
                    }
                ],
                "strategies": strategies,
            }
        ],
    }


def test_protocol_check_rejects_changed_fold_or_baseline_output() -> None:
    baseline = _report()
    changed_fold = deepcopy(baseline)
    changed_fold["products"][0]["folds"][0]["test_start_timestamp"] = 99
    with pytest.raises(ValueError, match="test_start_timestamp"):
        assert_same_evaluation_protocol(baseline, changed_fold)

    changed_plain = deepcopy(baseline)
    changed_plain["products"][0]["strategies"]["pure_market_making"][
        "total_net_profit"
    ] = 99.0
    with pytest.raises(ValueError, match="pure_market_making"):
        assert_same_evaluation_protocol(baseline, changed_plain)


def test_comparison_reports_classification_and_economic_differences() -> None:
    baseline = _report()
    event = deepcopy(baseline)
    event["summary"]["model_metrics"] = {"macro_f1": 0.45, "accuracy": 0.48}
    event["summary"]["strategy_total_net_profit"]["ml_gated"] = 15.0
    event["products"][0]["model_metrics"]["macro_f1"] = 0.45
    event["products"][0]["strategies"]["ml_gated"]["total_net_profit"] = 15.0

    comparison = build_baseline_comparison(baseline, event)

    assert comparison["macro_f1_difference"] == pytest.approx(0.05)
    assert comparison["accuracy_difference"] == pytest.approx(-0.02)
    assert comparison["event_minus_baseline_ml_total_net_profit"] == 3.0
    assert comparison["event_model_beats_baseline_model"] == 1
    assert comparison["event_model_ties_baseline_model"] == 0
    assert comparison["event_ml_minus_plain_total_net_profit"] == 5.0
