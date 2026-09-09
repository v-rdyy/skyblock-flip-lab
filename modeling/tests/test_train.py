import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from modeling.train import ModelConfig, train_item


def make_rows(count=120):
    labels = ("down", "flat", "up")
    levels = (100.0, 100.0, 100.0, 102.0, 102.0, 100.0, 100.0, 100.0, 98.0, 98.0)
    return [
        {
            "product_id": "ITEM_A",
            "timestamp": 1_700_000_000_000 + idx * 20_000,
            "mid_price": levels[(idx // 5) % len(levels)],
            "spread": 1.0,
            "spread_pct": 0.01,
            "momentum_5t": 0.001,
            "momentum_20t": 0.002,
            "volatility_20t": 0.003,
            "volume_imbalance": 0.1,
            "label_direction_5t": labels[idx % 3],
        }
        for idx in range(count)
    ]


class FakeSource:
    def rows_for(self, product_id):
        assert product_id == "ITEM_A"
        return make_rows()

    def available_products(self):
        return ["ITEM_A"]


class FakeBackend:
    def fit(self, train_x, train_y, validation_x, validation_y, config):
        self.validation_length = len(validation_x)
        return {"trained": True}

    def predict(self, model, matrix):
        return [[0.2, 0.6, 0.2] for _ in matrix]

    def save(self, model, path):
        path.write_text("fake model\n")

    def feature_importance(self, model):
        return [float(idx) for idx in range(7)]

    def best_iteration(self, model):
        return 7


class FakeTracker:
    def __init__(self):
        self.calls = []

    def log_run(self, product_id, parameters, metrics, artifacts):
        self.calls.append((product_id, parameters, metrics, artifacts))
        return "run-123"


def test_train_item_writes_reproducible_artifacts(tmp_path):
    tracker = FakeTracker()

    result = train_item(
        FakeSource(),
        "ITEM_A",
        output_dir=tmp_path,
        config=ModelConfig(num_boost_round=10, early_stopping_rounds=2),
        backend=FakeBackend(),
        tracker=tracker,
    )

    metadata = json.loads((tmp_path / "ITEM_A" / "metadata.json").read_text())
    with (tmp_path / "ITEM_A" / "test_predictions.csv").open() as handle:
        predictions = list(csv.DictReader(handle))

    assert (tmp_path / "ITEM_A" / "model.txt").exists()
    assert len(predictions) == 19
    assert metadata["split"]["purged_train_validation_rows"] == 5
    assert metadata["split"]["purged_validation_test_rows"] == 5
    assert metadata["mlflow_run_id"] == "run-123"
    assert result.mlflow_run_id == "run-123"
    assert result.flat_band_pct >= 0.0
    assert tracker.calls[0][0] == "ITEM_A"
