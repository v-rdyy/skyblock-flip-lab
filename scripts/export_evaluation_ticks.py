"""Export one provenance-aware, fixed-cadence evaluation dataset."""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from features.compute import RawTick
from scripts.backfill_coflnet import load_products, load_source_manifest


DEFAULT_OUTPUT_DIR = Path("data/evaluation-ticks")
DEFAULT_REPORT_PATH = Path("artifacts/backfill/evaluation_export.json")


@dataclass(frozen=True)
class SourcedTick:
    tick: RawTick
    data_source: str


def _ceiling(timestamp_ms: int, interval_ms: int) -> int:
    return ((timestamp_ms + interval_ms - 1) // interval_ms) * interval_ms


def select_canonical_ticks(
    rows: Sequence[SourcedTick],
    start_ms: int,
    end_ms: int,
    cutover_ms: int,
    interval_ms: int,
) -> list[RawTick]:
    """Apply the source boundary and select the last observation per completed bin."""
    if start_ms >= end_ms:
        raise ValueError("evaluation start must be before end")
    if interval_ms <= 0:
        raise ValueError("interval_ms must be positive")

    selected: dict[int, RawTick] = {}
    for sourced in sorted(rows, key=lambda value: value.tick.timestamp):
        tick = sourced.tick
        if sourced.data_source == "coflnet":
            if tick.timestamp >= cutover_ms:
                continue
            canonical_timestamp = tick.timestamp
        elif sourced.data_source == "hypixel_live":
            if tick.timestamp < cutover_ms:
                continue
            canonical_timestamp = _ceiling(tick.timestamp, interval_ms)
            if canonical_timestamp - interval_ms < cutover_ms:
                continue
        else:
            continue
        if not start_ms <= canonical_timestamp < end_ms:
            continue
        selected[canonical_timestamp] = RawTick(
            product_id=tick.product_id,
            buy_price=tick.buy_price,
            sell_price=tick.sell_price,
            buy_volume=tick.buy_volume,
            sell_volume=tick.sell_volume,
            buy_orders=tick.buy_orders,
            sell_orders=tick.sell_orders,
            timestamp=canonical_timestamp,
        )
    return [selected[timestamp] for timestamp in sorted(selected)]


def load_sourced_ticks(
    postgres_dsn: str,
    product_id: str,
    start_ms: int,
    end_ms: int,
    table_name: str = "bazaar_ticks",
) -> list[SourcedTick]:
    import psycopg
    from psycopg import sql

    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table_name):
        raise ValueError(f"invalid SQL table name: {table_name!r}")
    query = sql.SQL(
        "SELECT product_id, buy_price, sell_price, buy_volume, sell_volume, "
        "buy_orders, sell_orders, timestamp, data_source FROM {} "
        "WHERE product_id = %s AND timestamp >= %s AND timestamp < %s "
        "ORDER BY timestamp"
    ).format(sql.Identifier(table_name))
    with psycopg.connect(postgres_dsn) as connection:
        with connection.cursor() as cursor:
            cursor.execute(query, (product_id, start_ms, end_ms))
            return [SourcedTick(RawTick(*row[:8]), str(row[8])) for row in cursor.fetchall()]


def write_ticks(path: str | Path, rows: Iterable[RawTick]) -> int:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = (
        "product_id",
        "timestamp",
        "buy_price",
        "sell_price",
        "buy_volume",
        "sell_volume",
        "buy_orders",
        "sell_orders",
    )
    count = 0
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for tick in rows:
            writer.writerow(
                {
                    "product_id": tick.product_id,
                    "timestamp": tick.timestamp,
                    "buy_price": tick.buy_price,
                    "sell_price": tick.sell_price,
                    "buy_volume": tick.buy_volume,
                    "sell_volume": tick.sell_volume,
                    "buy_orders": tick.buy_orders,
                    "sell_orders": tick.sell_orders,
                }
            )
            count += 1
    return count


def _gap_summary(rows: Sequence[RawTick], interval_ms: int) -> dict[str, int | None]:
    gaps = [right.timestamp - left.timestamp for left, right in zip(rows, rows[1:])]
    excessive = [gap for gap in gaps if gap > int(interval_ms * 1.5)]
    return {
        "rows": len(rows),
        "first_timestamp_ms": rows[0].timestamp if rows else None,
        "last_timestamp_ms": rows[-1].timestamp if rows else None,
        "gap_count": len(excessive),
        "largest_gap_ms": max(excessive, default=0),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres-dsn", default=os.environ.get("POSTGRES_DSN"))
    parser.add_argument("--products-file", default="data/products.json")
    parser.add_argument("--source-manifest", default="data/data_sources.json")
    parser.add_argument("--raw-table-name", default=os.environ.get("RAW_TICK_TABLE", "bazaar_ticks"))
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    parser.add_argument("--report-path", default=str(DEFAULT_REPORT_PATH))
    parser.add_argument(
        "--end-timestamp-ms",
        type=int,
        help="Exclusive end; defaults to the source cutover for a historical-only baseline",
    )
    args = parser.parse_args()
    if not args.postgres_dsn:
        raise SystemExit("--postgres-dsn or POSTGRES_DSN is required")

    manifest = load_source_manifest(args.source_manifest)
    start_ms = int(manifest["historical"]["start_inclusive_ms"])
    cutover_ms = int(manifest["cutover_timestamp_ms"])
    interval_ms = int(manifest["evaluation_cadence_ms"])
    end_ms = args.end_timestamp_ms or cutover_ms
    output_dir = Path(args.output_dir)
    products = load_products(args.products_file)
    product_reports: dict[str, dict[str, int | None]] = {}
    for product_id in products:
        sourced = load_sourced_ticks(
            args.postgres_dsn,
            product_id,
            max(0, start_ms - interval_ms),
            end_ms,
            args.raw_table_name,
        )
        rows = select_canonical_ticks(
            sourced,
            start_ms,
            end_ms,
            cutover_ms,
            interval_ms,
        )
        write_ticks(output_dir / f"{product_id}.csv", rows)
        product_reports[product_id] = _gap_summary(rows, interval_ms)

    report = {
        "start_inclusive_ms": start_ms,
        "end_exclusive_ms": end_ms,
        "cutover_timestamp_ms": cutover_ms,
        "cadence_ms": interval_ms,
        "products": product_reports,
        "summary": {
            "products": len(products),
            "rows": sum(int(value["rows"] or 0) for value in product_reports.values()),
            "gap_count": sum(
                int(value["gap_count"] or 0) for value in product_reports.values()
            ),
            "largest_gap_ms": max(
                (int(value["largest_gap_ms"] or 0) for value in product_reports.values()),
                default=0,
            ),
        },
    }
    report_path = Path(args.report_path)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open("w") as handle:
        json.dump(report, handle, indent=2, sort_keys=True)
        handle.write("\n")
    print(
        f"Exported {report['summary']['rows']:,} canonical ticks for "
        f"{len(products)} products to {output_dir}"
    )


if __name__ == "__main__":
    main()
