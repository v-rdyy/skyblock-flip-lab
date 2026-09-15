"""Feature-store readers and strict chronological splitting for Stage 6."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence

from features.backfill import compute_rows, load_raw_ticks
from features.consumer import DEFAULT_FEATURE_TABLE, FEATURE_COLUMNS


MODEL_FEATURES = (
    "mid_price",
    "spread",
    "spread_pct",
    "momentum_5t",
    "momentum_20t",
    "volatility_20t",
    "volume_imbalance",
)

LABEL_TO_INDEX = {"down": 0, "flat": 1, "up": 2}
INDEX_TO_LABEL = {value: key for key, value in LABEL_TO_INDEX.items()}


class FeatureSource(Protocol):
    def available_products(self) -> list[str]: ...

    def rows_for(self, product_id: str) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class TimeSplit:
    train: list[dict[str, Any]]
    validation: list[dict[str, Any]]
    test: list[dict[str, Any]]
    purged_train_validation: list[dict[str, Any]]
    purged_validation_test: list[dict[str, Any]]


def chronological_split(
    rows: Sequence[Mapping[str, Any]],
    train_fraction: float = 0.60,
    validation_fraction: float = 0.20,
    purge_ticks: int = 5,
) -> TimeSplit:
    """
    Split in timestamp order and purge each five-tick label horizon boundary.

    No row is shuffled. The purged gaps ensure a training label cannot use a
    future tick that belongs to validation, and a validation label cannot use
    a future tick that belongs to test.
    """
    if train_fraction <= 0 or validation_fraction <= 0:
        raise ValueError("train and validation fractions must be positive")
    if train_fraction + validation_fraction >= 1:
        raise ValueError("train_fraction + validation_fraction must be less than 1")
    if purge_ticks < 0:
        raise ValueError("purge_ticks must be non-negative")

    ordered = [dict(row) for row in sorted(rows, key=lambda row: int(row["timestamp"]))]
    timestamps = [int(row["timestamp"]) for row in ordered]
    if len(timestamps) != len(set(timestamps)):
        raise ValueError("feature rows must have unique timestamps per product")
    if not ordered:
        raise ValueError("cannot split an empty feature dataset")

    product_ids = {str(row["product_id"]) for row in ordered}
    if len(product_ids) != 1:
        raise ValueError("chronological_split accepts rows for exactly one product")

    train_boundary = int(len(ordered) * train_fraction)
    validation_boundary = int(len(ordered) * (train_fraction + validation_fraction))
    train_stop = train_boundary - purge_ticks
    validation_stop = validation_boundary - purge_ticks
    if train_stop <= 0 or validation_stop <= train_boundary or validation_boundary >= len(ordered):
        raise ValueError("dataset is too small for the requested split and purge")

    return TimeSplit(
        train=ordered[:train_stop],
        purged_train_validation=ordered[train_stop:train_boundary],
        validation=ordered[train_boundary:validation_stop],
        purged_validation_test=ordered[validation_stop:validation_boundary],
        test=ordered[validation_boundary:],
    )


def rows_to_matrix(
    rows: Sequence[Mapping[str, Any]],
    feature_columns: Sequence[str] = MODEL_FEATURES,
) -> tuple[list[list[float]], list[int]]:
    if not feature_columns or len(feature_columns) != len(set(feature_columns)):
        raise ValueError("feature_columns must be non-empty and unique")
    matrix: list[list[float]] = []
    labels: list[int] = []
    for row in rows:
        matrix.append(
            [
                float("nan") if row[name] is None else float(row[name])
                for name in feature_columns
            ]
        )
        try:
            labels.append(LABEL_TO_INDEX[str(row["label_direction_5t"])])
        except KeyError as exc:
            raise ValueError(f"Unknown label: {row['label_direction_5t']!r}") from exc
    return matrix, labels


def _clean_forward_returns(
    rows: Sequence[Mapping[str, Any]],
    horizon_ticks: int,
    max_gap_ms: int | None,
) -> list[tuple[int, float]]:
    if horizon_ticks <= 0:
        raise ValueError("horizon_ticks must be positive")
    ordered = sorted(rows, key=lambda row: int(row["timestamp"]))
    returns: list[tuple[int, float]] = []
    for idx in range(len(ordered) - horizon_ticks):
        window = ordered[idx : idx + horizon_ticks + 1]
        if max_gap_ms is not None:
            gaps = [
                int(window[offset + 1]["timestamp"]) - int(window[offset]["timestamp"])
                for offset in range(horizon_ticks)
            ]
            if max(gaps) > max_gap_ms:
                continue
        mid_now = float(window[0]["mid_price"])
        mid_future = float(window[-1]["mid_price"])
        if mid_now == 0.0:
            continue
        returns.append((idx, (mid_future - mid_now) / mid_now))
    return returns


def fit_flat_band_pct(
    training_rows: Sequence[Mapping[str, Any]],
    quantile: float = 0.50,
    horizon_ticks: int = 5,
    max_gap_ms: int | None = 60_000,
) -> float:
    """Fit a per-item movement threshold using training-era rows only."""
    if not 0.0 < quantile < 1.0:
        raise ValueError("quantile must be between 0 and 1")
    absolute_returns = sorted(
        abs(value)
        for _, value in _clean_forward_returns(training_rows, horizon_ticks, max_gap_ms)
    )
    if not absolute_returns:
        raise ValueError("no gap-clean training returns are available to fit a flat band")
    index = min(int(len(absolute_returns) * quantile), len(absolute_returns) - 1)
    return absolute_returns[index]


def relabel_rows(
    rows: Sequence[Mapping[str, Any]],
    flat_band_pct: float,
    horizon_ticks: int = 5,
    max_gap_ms: int | None = 60_000,
) -> list[dict[str, Any]]:
    """Apply one fitted threshold without reading across the supplied split."""
    if flat_band_pct < 0:
        raise ValueError("flat_band_pct must be non-negative")
    ordered = [dict(row) for row in sorted(rows, key=lambda row: int(row["timestamp"]))]
    labeled = []
    for idx, change in _clean_forward_returns(ordered, horizon_ticks, max_gap_ms):
        row = dict(ordered[idx])
        row["label_direction_5t"] = (
            "up"
            if change > flat_band_pct
            else "down"
            if change < -flat_band_pct
            else "flat"
        )
        labeled.append(row)
    return labeled


class CsvFeatureSource:
    """Replays exported ticks through the Stage 5 processor for local training."""

    def __init__(
        self,
        ticks_dir: str | Path,
        thresholds: Mapping[str, float] | None = None,
        max_gap_ms: int | None = 60_000,
    ) -> None:
        self.ticks_dir = Path(ticks_dir)
        self.thresholds = dict(thresholds or {})
        self.max_gap_ms = max_gap_ms

    def available_products(self) -> list[str]:
        products = {path.stem for path in self.ticks_dir.glob("*.csv")}
        if self.thresholds:
            products &= set(self.thresholds)
        return sorted(products)

    def rows_for(self, product_id: str) -> list[dict[str, Any]]:
        # Stage 6 refits labels from training-era mid prices. This value is
        # only needed to pass rows through the shared Stage 5 materializer.
        threshold = self.thresholds.get(product_id, 0.0)
        path = self.ticks_dir / f"{product_id}.csv"
        if not path.exists():
            raise FileNotFoundError(path)
        return compute_rows(
            load_raw_ticks(path),
            threshold,
            max_gap_ms=self.max_gap_ms,
        )


class TimescaleFeatureSource:
    """Read completed Layer 3 rows from TimescaleDB."""

    def __init__(self, postgres_dsn: str, table_name: str = DEFAULT_FEATURE_TABLE) -> None:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table_name):
            raise ValueError(f"Invalid SQL table name: {table_name!r}")
        self.postgres_dsn = postgres_dsn
        self.table_name = table_name

    def available_products(self) -> list[str]:
        import psycopg
        from psycopg import sql

        query = sql.SQL("SELECT DISTINCT product_id FROM {} ORDER BY product_id").format(
            sql.Identifier(self.table_name)
        )
        with psycopg.connect(self.postgres_dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query)
                return [str(row[0]) for row in cursor.fetchall()]

    def rows_for(self, product_id: str) -> list[dict[str, Any]]:
        import psycopg
        from psycopg import sql

        columns = sql.SQL(", ").join(sql.Identifier(column) for column in FEATURE_COLUMNS)
        query = sql.SQL(
            "SELECT {} FROM {} WHERE product_id = %s ORDER BY timestamp ASC"
        ).format(columns, sql.Identifier(self.table_name))
        with psycopg.connect(self.postgres_dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, (product_id,))
                return [dict(zip(FEATURE_COLUMNS, row)) for row in cursor.fetchall()]
