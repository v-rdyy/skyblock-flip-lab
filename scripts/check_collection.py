#!/usr/bin/env python3
"""Gate artifact regeneration on fresh, continuous raw-tick coverage."""

from __future__ import annotations

import argparse
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from features.raw_archiver import DEFAULT_PRODUCTS_PATH, load_product_ids
from scripts.export_timescale_ticks import DEFAULT_RAW_TICK_TABLE, validate_table_name


@dataclass(frozen=True)
class ProductCoverage:
    product_id: str
    rows: int
    first_timestamp: int
    last_timestamp: int
    gaps_over_limit: int
    largest_gap_ms: int


def load_coverage(
    postgres_dsn: str,
    table_name: str,
    product_ids: Iterable[str],
    start_timestamp_ms: int,
    max_gap_ms: int,
) -> dict[str, ProductCoverage]:
    import psycopg
    from psycopg import sql

    table_name = validate_table_name(table_name)
    query = sql.SQL(
        "WITH ordered AS ("
        "SELECT product_id, timestamp, "
        "lag(timestamp) OVER (PARTITION BY product_id ORDER BY timestamp) AS previous_timestamp "
        "FROM {} WHERE product_id = ANY(%s) AND timestamp >= %s"
        ") "
        "SELECT product_id, count(*), min(timestamp), max(timestamp), "
        "count(*) FILTER (WHERE timestamp - previous_timestamp > %s), "
        "coalesce(max(timestamp - previous_timestamp), 0) "
        "FROM ordered GROUP BY product_id ORDER BY product_id"
    ).format(sql.Identifier(table_name))

    selected = sorted(product_ids)
    with psycopg.connect(postgres_dsn) as connection:
        with connection.cursor() as cursor:
            cursor.execute(query, (selected, start_timestamp_ms, max_gap_ms))
            rows = cursor.fetchall()

    return {
        row[0]: ProductCoverage(
            product_id=row[0],
            rows=int(row[1]),
            first_timestamp=int(row[2]),
            last_timestamp=int(row[3]),
            gaps_over_limit=int(row[4]),
            largest_gap_ms=int(row[5]),
        )
        for row in rows
    }


def assess_collection(
    coverage: dict[str, ProductCoverage],
    expected_product_ids: Iterable[str],
    start_timestamp_ms: int,
    now_timestamp_ms: int,
    minimum_days: float,
    max_gap_ms: int,
    max_staleness_ms: int,
) -> list[str]:
    failures: list[str] = []
    expected = sorted(expected_product_ids)
    required_duration_ms = int(minimum_days * 86_400_000)

    if now_timestamp_ms - start_timestamp_ms < required_duration_ms:
        actual_days = (now_timestamp_ms - start_timestamp_ms) / 86_400_000
        failures.append(
            f"collection duration is {actual_days:.2f} days; {minimum_days:g} required"
        )

    for product_id in expected:
        stats = coverage.get(product_id)
        if stats is None:
            failures.append(f"{product_id}: no rows in requested window")
            continue
        if stats.first_timestamp - start_timestamp_ms > max_gap_ms:
            failures.append(
                f"{product_id}: first tick starts "
                f"{(stats.first_timestamp - start_timestamp_ms) / 1_000:.1f}s late"
            )
        if now_timestamp_ms - stats.last_timestamp > max_staleness_ms:
            failures.append(
                f"{product_id}: newest tick is "
                f"{(now_timestamp_ms - stats.last_timestamp) / 1_000:.1f}s stale"
            )
        if stats.gaps_over_limit:
            failures.append(
                f"{product_id}: {stats.gaps_over_limit} gaps exceed "
                f"{max_gap_ms / 1_000:g}s (largest {stats.largest_gap_ms / 1_000:.1f}s)"
            )
    return failures


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Check whether raw history is ready for fresh artifact regeneration"
    )
    parser.add_argument("--postgres-dsn", default=os.environ.get("POSTGRES_DSN"))
    parser.add_argument(
        "--products-file",
        default=os.environ.get("PRODUCTS_PATH", str(DEFAULT_PRODUCTS_PATH)),
    )
    parser.add_argument(
        "--table-name",
        default=os.environ.get("RAW_TICK_TABLE", DEFAULT_RAW_TICK_TABLE),
    )
    parser.add_argument("--start-timestamp-ms", type=int, required=True)
    parser.add_argument("--minimum-days", type=float, default=14.0)
    parser.add_argument("--max-gap-seconds", type=float, default=60.0)
    parser.add_argument("--max-staleness-seconds", type=float, default=120.0)
    args = parser.parse_args()

    if not args.postgres_dsn:
        raise SystemExit("--postgres-dsn or POSTGRES_DSN is required")
    if args.minimum_days <= 0 or args.max_gap_seconds <= 0 or args.max_staleness_seconds <= 0:
        raise SystemExit("duration, gap, and staleness limits must be positive")

    product_ids = load_product_ids(args.products_file)
    max_gap_ms = int(args.max_gap_seconds * 1_000)
    coverage = load_coverage(
        args.postgres_dsn,
        args.table_name,
        product_ids,
        args.start_timestamp_ms,
        max_gap_ms,
    )
    now_ms = time.time_ns() // 1_000_000
    failures = assess_collection(
        coverage,
        product_ids,
        args.start_timestamp_ms,
        now_ms,
        args.minimum_days,
        max_gap_ms,
        int(args.max_staleness_seconds * 1_000),
    )

    print(f"{'ITEM':<36} {'ROWS':>8} {'GAPS':>7} {'MAX GAP':>10}")
    print("-" * 66)
    for product_id in sorted(product_ids):
        stats = coverage.get(product_id)
        if stats is None:
            print(f"{product_id:<36} {'-':>8} {'-':>7} {'-':>10}")
        else:
            print(
                f"{product_id:<36} {stats.rows:>8,} {stats.gaps_over_limit:>7,} "
                f"{stats.largest_gap_ms / 1_000:>9.1f}s"
            )

    if failures:
        print("\nNOT READY")
        for failure in failures:
            print(f"- {failure}")
        raise SystemExit(1)
    print("\nREADY: duration, product coverage, continuity, and freshness checks passed")


if __name__ == "__main__":
    main()
