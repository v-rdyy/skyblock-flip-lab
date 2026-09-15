"""Stage 6 per-item LightGBM training with MLflow tracking."""

from __future__ import annotations

import argparse
import csv
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Protocol, Sequence

from features.consumer import DEFAULT_FEATURE_TABLE, DEFAULT_THRESHOLDS_PATH, load_thresholds
from modeling.data import (
    INDEX_TO_LABEL,
    MODEL_FEATURES,
    CsvFeatureSource,
    FeatureSource,
    TimescaleFeatureSource,
    chronological_split,
    fit_flat_band_pct,
    relabel_rows,
    rows_to_matrix,
)
from modeling.metrics import classification_metrics


@dataclass(frozen=True)
class ModelConfig:
    train_fraction: float = 0.60
    validation_fraction: float = 0.20
    purge_ticks: int = 5
    flat_band_quantile: float = 0.50
    max_label_gap_ms: int = 60_000
    learning_rate: float = 0.05
    num_leaves: int = 31
    min_data_in_leaf: int = 20
    feature_fraction: float = 0.90
    bagging_fraction: float = 0.90
    bagging_freq: int = 1
    lambda_l2: float = 1.0
    num_boost_round: int = 500
    early_stopping_rounds: int = 40
    seed: int = 42

    def lightgbm_params(self) -> dict[str, Any]:
        return {
            "objective": "multiclass",
            "num_class": 3,
            "metric": "multi_logloss",
            "learning_rate": self.learning_rate,
            "num_leaves": self.num_leaves,
            "min_data_in_leaf": self.min_data_in_leaf,
            "feature_fraction": self.feature_fraction,
            "bagging_fraction": self.bagging_fraction,
            "bagging_freq": self.bagging_freq,
            "lambda_l2": self.lambda_l2,
            "seed": self.seed,
            "feature_fraction_seed": self.seed,
            "bagging_seed": self.seed,
            "data_random_seed": self.seed,
            "num_threads": 1,
            "verbosity": -1,
        }


class ModelBackend(Protocol):
    def fit(
        self,
        train_x: Sequence[Sequence[float]],
        train_y: Sequence[int],
        validation_x: Sequence[Sequence[float]],
        validation_y: Sequence[int],
        config: ModelConfig,
    ) -> Any: ...

    def predict(self, model: Any, matrix: Sequence[Sequence[float]]) -> list[list[float]]: ...

    def save(self, model: Any, path: Path) -> None: ...

    def feature_importance(self, model: Any) -> list[float]: ...

    def best_iteration(self, model: Any) -> int: ...


class LightGBMBackend:
    def __init__(self, feature_names: Sequence[str] = MODEL_FEATURES) -> None:
        if not feature_names or len(feature_names) != len(set(feature_names)):
            raise ValueError("feature_names must be non-empty and unique")
        self.feature_names = tuple(feature_names)

    def fit(
        self,
        train_x: Sequence[Sequence[float]],
        train_y: Sequence[int],
        validation_x: Sequence[Sequence[float]],
        validation_y: Sequence[int],
        config: ModelConfig,
    ) -> Any:
        import lightgbm as lgb
        import numpy as np

        training = lgb.Dataset(
            np.asarray(train_x, dtype=float),
            label=np.asarray(train_y, dtype=int),
            feature_name=list(self.feature_names),
        )
        validation = lgb.Dataset(
            np.asarray(validation_x, dtype=float),
            label=np.asarray(validation_y, dtype=int),
            reference=training,
            feature_name=list(self.feature_names),
        )
        return lgb.train(
            config.lightgbm_params(),
            training,
            num_boost_round=config.num_boost_round,
            valid_sets=[validation],
            valid_names=["validation"],
            callbacks=[
                lgb.early_stopping(config.early_stopping_rounds, verbose=False),
                lgb.log_evaluation(period=0),
            ],
        )

    def predict(self, model: Any, matrix: Sequence[Sequence[float]]) -> list[list[float]]:
        import numpy as np

        probabilities = model.predict(
            np.asarray(matrix, dtype=float),
            num_iteration=model.best_iteration,
        )
        return [[float(value) for value in row] for row in probabilities]

    def save(self, model: Any, path: Path) -> None:
        model.save_model(str(path), num_iteration=model.best_iteration)

    def feature_importance(self, model: Any) -> list[float]:
        return [float(value) for value in model.feature_importance(importance_type="gain")]

    def best_iteration(self, model: Any) -> int:
        return int(model.best_iteration)


class RunTracker(Protocol):
    def log_run(
        self,
        product_id: str,
        parameters: Mapping[str, Any],
        metrics: Mapping[str, float],
        artifacts: Sequence[Path],
    ) -> Optional[str]: ...


class NullTracker:
    def log_run(
        self,
        product_id: str,
        parameters: Mapping[str, Any],
        metrics: Mapping[str, float],
        artifacts: Sequence[Path],
    ) -> Optional[str]:
        return None


class MLflowTracker:
    def __init__(self, tracking_uri: str, experiment_name: str) -> None:
        self.tracking_uri = tracking_uri
        self.experiment_name = experiment_name

    def log_run(
        self,
        product_id: str,
        parameters: Mapping[str, Any],
        metrics: Mapping[str, float],
        artifacts: Sequence[Path],
    ) -> Optional[str]:
        import mlflow

        mlflow.set_tracking_uri(self.tracking_uri)
        mlflow.set_experiment(self.experiment_name)
        with mlflow.start_run(run_name=product_id) as run:
            mlflow.log_params({key: value for key, value in parameters.items()})
            mlflow.log_metrics({key: float(value) for key, value in metrics.items()})
            for artifact in artifacts:
                mlflow.log_artifact(str(artifact))
            return str(run.info.run_id)


@dataclass(frozen=True)
class TrainingResult:
    product_id: str
    flat_band_pct: float
    model_path: str
    metadata_path: str
    predictions_path: str
    validation_metrics: dict[str, float]
    test_metrics: dict[str, float]
    mlflow_run_id: Optional[str]


def _class_counts(labels: Sequence[int]) -> dict[str, int]:
    return {
        INDEX_TO_LABEL[class_id]: sum(label == class_id for label in labels)
        for class_id in sorted(INDEX_TO_LABEL)
    }


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    with path.open("w") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")


def _write_predictions(
    path: Path,
    rows: Sequence[Mapping[str, Any]],
    probabilities: Sequence[Sequence[float]],
) -> None:
    with path.open("w", newline="") as handle:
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
        for row, probability in zip(rows, probabilities):
            prediction_index = max(range(len(probability)), key=lambda idx: probability[idx])
            writer.writerow(
                {
                    "product_id": row["product_id"],
                    "timestamp": row["timestamp"],
                    "actual_label": row["label_direction_5t"],
                    "prediction": INDEX_TO_LABEL[prediction_index],
                    "confidence": max(probability),
                    "prob_down": probability[0],
                    "prob_flat": probability[1],
                    "prob_up": probability[2],
                }
            )


def train_item(
    source: FeatureSource,
    product_id: str,
    output_dir: str | Path,
    config: ModelConfig | None = None,
    backend: ModelBackend | None = None,
    tracker: RunTracker | None = None,
) -> TrainingResult:
    config = config or ModelConfig()
    backend = backend or LightGBMBackend()
    tracker = tracker or NullTracker()

    rows = source.rows_for(product_id)
    raw_split = chronological_split(
        rows,
        train_fraction=config.train_fraction,
        validation_fraction=config.validation_fraction,
        purge_ticks=config.purge_ticks,
    )
    flat_band_pct = fit_flat_band_pct(
        raw_split.train,
        quantile=config.flat_band_quantile,
        max_gap_ms=config.max_label_gap_ms,
    )
    train_rows = relabel_rows(
        raw_split.train,
        flat_band_pct,
        max_gap_ms=config.max_label_gap_ms,
    )
    validation_rows = relabel_rows(
        raw_split.validation,
        flat_band_pct,
        max_gap_ms=config.max_label_gap_ms,
    )
    test_rows = relabel_rows(
        raw_split.test,
        flat_band_pct,
        max_gap_ms=config.max_label_gap_ms,
    )
    train_x, train_y = rows_to_matrix(train_rows)
    validation_x, validation_y = rows_to_matrix(validation_rows)
    test_x, test_y = rows_to_matrix(test_rows)

    if set(train_y) != set(INDEX_TO_LABEL):
        raise ValueError(
            f"{product_id} training split does not contain all three labels: "
            f"{_class_counts(train_y)}"
        )

    model = backend.fit(train_x, train_y, validation_x, validation_y, config)
    validation_probabilities = backend.predict(model, validation_x)
    test_probabilities = backend.predict(model, test_x)
    validation_metrics = classification_metrics(validation_y, validation_probabilities)
    test_metrics = classification_metrics(test_y, test_probabilities)

    item_dir = Path(output_dir) / product_id
    item_dir.mkdir(parents=True, exist_ok=True)
    model_path = item_dir / "model.txt"
    metadata_path = item_dir / "metadata.json"
    predictions_path = item_dir / "test_predictions.csv"
    backend.save(model, model_path)
    _write_predictions(predictions_path, test_rows, test_probabilities)

    importance = dict(zip(MODEL_FEATURES, backend.feature_importance(model)))
    metadata: dict[str, Any] = {
        "product_id": product_id,
        "flat_band_pct": flat_band_pct,
        "feature_columns": list(MODEL_FEATURES),
        "label_mapping": INDEX_TO_LABEL,
        "model_config": asdict(config),
        "best_iteration": backend.best_iteration(model),
        "feature_importance_gain": importance,
        "split": {
            "train_rows": len(train_rows),
            "validation_rows": len(validation_rows),
            "test_rows": len(test_rows),
            "purged_train_validation_rows": len(raw_split.purged_train_validation),
            "purged_validation_test_rows": len(raw_split.purged_validation_test),
            "train_start_timestamp": train_rows[0]["timestamp"],
            "train_end_timestamp": train_rows[-1]["timestamp"],
            "validation_start_timestamp": validation_rows[0]["timestamp"],
            "validation_end_timestamp": validation_rows[-1]["timestamp"],
            "test_start_timestamp": test_rows[0]["timestamp"],
            "test_end_timestamp": test_rows[-1]["timestamp"],
        },
        "class_counts": {
            "train": _class_counts(train_y),
            "validation": _class_counts(validation_y),
            "test": _class_counts(test_y),
        },
        "validation_metrics": validation_metrics,
        "test_metrics": test_metrics,
        "mlflow_run_id": None,
    }
    _write_json(metadata_path, metadata)

    tracking_metrics = {
        **{f"validation_{key}": value for key, value in validation_metrics.items()},
        **{f"test_{key}": value for key, value in test_metrics.items()},
    }
    tracking_parameters = {
        "product_id": product_id,
        "flat_band_pct": flat_band_pct,
        "feature_count": len(MODEL_FEATURES),
        "train_rows": len(train_rows),
        "validation_rows": len(validation_rows),
        "test_rows": len(test_rows),
        **asdict(config),
    }
    run_id = tracker.log_run(
        product_id,
        tracking_parameters,
        tracking_metrics,
        [model_path, metadata_path, predictions_path],
    )
    metadata["mlflow_run_id"] = run_id
    _write_json(metadata_path, metadata)

    return TrainingResult(
        product_id=product_id,
        flat_band_pct=flat_band_pct,
        model_path=str(model_path),
        metadata_path=str(metadata_path),
        predictions_path=str(predictions_path),
        validation_metrics=validation_metrics,
        test_metrics=test_metrics,
        mlflow_run_id=run_id,
    )


def train_all(
    source: FeatureSource,
    output_dir: str | Path,
    products: Optional[Sequence[str]] = None,
    config: ModelConfig | None = None,
    backend: ModelBackend | None = None,
    tracker: RunTracker | None = None,
) -> list[TrainingResult]:
    selected = list(products) if products is not None else source.available_products()
    if not selected:
        raise ValueError("no products are available for training")

    results = []
    for product_id in selected:
        results.append(
            train_item(
                source,
                product_id,
                output_dir,
                config=config,
                backend=backend,
                tracker=tracker,
            )
        )

    summary_path = Path(output_dir) / "training_summary.json"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    _write_json(
        summary_path,
        {
            "items": [asdict(result) for result in results],
            "ranking_note": "Model metrics are diagnostic only; Stage 7 ranks held-out backtests.",
        },
    )
    _write_json(
        Path(output_dir) / "selected_thresholds.json",
        {result.product_id: result.flat_band_pct for result in results},
    )
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Train one LightGBM model per Bazaar item")
    parser.add_argument("--source", choices=("auto", "csv", "timescale"), default="auto")
    parser.add_argument("--ticks-dir", default="data/ticks")
    parser.add_argument("--postgres-dsn", default=os.environ.get("POSTGRES_DSN"))
    parser.add_argument("--table-name", default=os.environ.get("FEATURE_TABLE", DEFAULT_FEATURE_TABLE))
    parser.add_argument("--thresholds-file", default=str(DEFAULT_THRESHOLDS_PATH))
    parser.add_argument("--products-file", default="data/products.json")
    parser.add_argument("--output-dir", default="artifacts/models")
    parser.add_argument("--product", action="append", dest="products")
    parser.add_argument(
        "--tracking-uri",
        default=os.environ.get("MLFLOW_TRACKING_URI", "sqlite:///mlflow.db"),
    )
    parser.add_argument("--experiment", default="skyblock-per-item-models")
    parser.add_argument("--no-mlflow", action="store_true")
    parser.add_argument("--max-gap-seconds", type=int, default=60)
    args = parser.parse_args()

    thresholds = load_thresholds(args.thresholds_file)
    if args.products:
        products = args.products
    else:
        with open(args.products_file) as handle:
            product_payload = json.load(handle)
        if not isinstance(product_payload, list) or not all(
            isinstance(product_id, str) and product_id for product_id in product_payload
        ):
            raise SystemExit("--products-file must contain a JSON array of product ids")
        products = product_payload
    source_name = args.source
    if source_name == "auto":
        source_name = "timescale" if args.postgres_dsn else "csv"

    if source_name == "timescale":
        if not args.postgres_dsn:
            raise SystemExit("--postgres-dsn or POSTGRES_DSN is required for Timescale")
        source: FeatureSource = TimescaleFeatureSource(args.postgres_dsn, args.table_name)
    else:
        if args.max_gap_seconds < 0:
            raise SystemExit("--max-gap-seconds must be non-negative")
        source = CsvFeatureSource(
            args.ticks_dir,
            thresholds,
            max_gap_ms=(None if args.max_gap_seconds == 0 else args.max_gap_seconds * 1_000),
        )

    tracker: RunTracker = (
        NullTracker()
        if args.no_mlflow
        else MLflowTracker(args.tracking_uri, args.experiment)
    )
    results = train_all(
        source,
        args.output_dir,
        products=products,
        tracker=tracker,
    )
    print(f"Trained {len(results)} per-item models into {args.output_dir}")


if __name__ == "__main__":
    main()
