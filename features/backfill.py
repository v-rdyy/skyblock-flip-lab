"""Backfill Stage 5 feature rows from exported Layer 1 CSV history."""

from __future__ import annotations

import argparse
import csv
import os
from pathlib import Path
from typing import Iterable, Mapping

from features.compute import RawTick
from features.consumer import (
    DEFAULT_FEATURE_TABLE,
    DEFAULT_RAW_TICK_TABLE,
    DEFAULT_THRESHOLDS_PATH,
    FeatureStoreWriter,
    FeatureStreamProcessor,
    TimescaleFeatureWriter,
    load_thresholds,
)


def load_raw_ticks(path: str | Path) -> list[RawTick]:
    """Load one product CSV, sort chronologically, and drop repeated timestamps."""
    ticks: list[RawTick] = []
    with open(path, newline="") as handle:
        for row in csv.DictReader(handle):
            ticks.append(
                RawTick(
                    product_id=row["product_id"],
                    buy_price=float(row["buy_price"]),
                    sell_price=float(row["sell_price"]),
                    buy_volume=int(row["buy_volume"]),
                    sell_volume=int(row["sell_volume"]),
                    buy_orders=int(row["buy_orders"]),
                    sell_orders=int(row["sell_orders"]),
                    timestamp=int(row["timestamp"]),
                )
            )

    ticks.sort(key=lambda tick: tick.timestamp)
    unique: list[RawTick] = []
    for tick in ticks:
        if unique and tick.timestamp == unique[-1].timestamp:
            continue
        unique.append(tick)
    return unique


def compute_rows(
    ticks: Iterable[RawTick],
    flat_band_pct: float,
    max_gap_ms: int | None = 60_000,
) -> list[dict]:
    """Materialize rows through the same guarded processor used by Redis."""
    processor = FeatureStreamProcessor(flat_band_pct, max_gap_ms=max_gap_ms)
    rows: list[dict] = []
    for tick in ticks:
        rows.extend(processor.process_tick(tick))
    return rows


def backfill_directory(
    data_dir: str | Path,
    thresholds: Mapping[str, float],
    writer: FeatureStoreWriter,
    batch_size: int = 1_000,
    max_gap_ms: int | None = 60_000,
) -> dict[str, int]:
    if batch_size <= 0:
        raise ValueError("batch_size must be positive")

    root = Path(data_dir)
    counts: dict[str, int] = {}
    for product_id, threshold in sorted(thresholds.items()):
        path = root / f"{product_id}.csv"
        if not path.exists():
            raise FileNotFoundError(f"Missing tick history for configured product: {path}")

        ticks = load_raw_ticks(path)
        for start in range(0, len(ticks), batch_size):
            writer.write_ticks(ticks[start : start + batch_size])

        rows = compute_rows(ticks, threshold, max_gap_ms=max_gap_ms)
        written = 0
        for start in range(0, len(rows), batch_size):
            written += writer.write_rows(rows[start : start + batch_size])
        counts[product_id] = written
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill Timescale features from tick CSVs")
    parser.add_argument("--data-dir", default="data/ticks")
    parser.add_argument("--thresholds-file", default=str(DEFAULT_THRESHOLDS_PATH))
    parser.add_argument("--postgres-dsn", default=os.environ.get("POSTGRES_DSN"))
    parser.add_argument("--table-name", default=os.environ.get("FEATURE_TABLE", DEFAULT_FEATURE_TABLE))
    parser.add_argument(
        "--raw-table-name",
        default=os.environ.get("RAW_TICK_TABLE", DEFAULT_RAW_TICK_TABLE),
    )
    parser.add_argument("--batch-size", type=int, default=1_000)
    parser.add_argument("--max-gap-seconds", type=int, default=60)
    args = parser.parse_args()

    if not args.postgres_dsn:
        raise SystemExit("--postgres-dsn or POSTGRES_DSN is required")
    if args.max_gap_seconds < 0:
        raise SystemExit("--max-gap-seconds must be non-negative")

    max_gap_ms = None if args.max_gap_seconds == 0 else args.max_gap_seconds * 1_000
    writer = TimescaleFeatureWriter(
        args.postgres_dsn,
        table_name=args.table_name,
        raw_table_name=args.raw_table_name,
    )
    counts = backfill_directory(
        args.data_dir,
        load_thresholds(args.thresholds_file),
        writer,
        batch_size=args.batch_size,
        max_gap_ms=max_gap_ms,
    )
    print(
        f"Archived raw ticks and wrote {sum(counts.values()):,} feature rows "
        f"for {len(counts)} products"
    )


if __name__ == "__main__":
    main()
