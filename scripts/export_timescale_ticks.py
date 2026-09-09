#!/usr/bin/env python3
"""Export durable raw Bazaar ticks from TimescaleDB to per-item CSV files."""

from __future__ import annotations

import argparse
import csv
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

if __package__:
    from scripts.export_ticks import CSV_FIELDS, GAP_THRESHOLD_MS, OUTPUT_DIR, get_working_set
else:
    from export_ticks import CSV_FIELDS, GAP_THRESHOLD_MS, OUTPUT_DIR, get_working_set

DEFAULT_RAW_TICK_TABLE = "bazaar_ticks"


@dataclass(frozen=True)
class ExportStats:
    product_id: str
    rows: int
    first_timestamp: int | None
    last_timestamp: int | None
    gaps: int


def validate_table_name(table_name: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table_name):
        raise ValueError(f"Invalid SQL table name: {table_name!r}")
    return table_name


def iter_product_rows(
    connection: Any,
    product_id: str,
    table_name: str,
    batch_size: int,
) -> Iterator[tuple[Any, ...]]:
    """Stream one product in chronological order without loading it into memory."""
    from psycopg import sql

    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    table_name = validate_table_name(table_name)
    query = sql.SQL(
        "SELECT product_id, buy_price, sell_price, buy_volume, sell_volume, "
        "buy_orders, sell_orders, timestamp FROM {} "
        "WHERE product_id = %s ORDER BY timestamp"
    ).format(sql.Identifier(table_name))

    with connection.cursor(name="raw_tick_export") as cursor:
        cursor.execute(query, (product_id,))
        while rows := cursor.fetchmany(batch_size):
            yield from rows


def write_product_csv(
    output_dir: str | Path,
    product_id: str,
    rows: Iterable[Sequence[Any]],
) -> ExportStats:
    """Write one product atomically and return continuity statistics."""
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    output_path = root / f"{product_id}.csv"
    temporary_path = output_path.with_suffix(".csv.tmp")

    row_count = 0
    first_timestamp: int | None = None
    last_timestamp: int | None = None
    gaps = 0

    try:
        with temporary_path.open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(CSV_FIELDS)
            for row in rows:
                timestamp = int(row[7])
                if first_timestamp is None:
                    first_timestamp = timestamp
                if last_timestamp is not None and timestamp - last_timestamp > GAP_THRESHOLD_MS:
                    gaps += 1
                writer.writerow(row)
                last_timestamp = timestamp
                row_count += 1
        temporary_path.replace(output_path)
    finally:
        temporary_path.unlink(missing_ok=True)

    return ExportStats(
        product_id=product_id,
        rows=row_count,
        first_timestamp=first_timestamp,
        last_timestamp=last_timestamp,
        gaps=gaps,
    )


def _format_timestamp(timestamp: int | None) -> str:
    if timestamp is None:
        return "-"
    return datetime.fromtimestamp(timestamp / 1_000, tz=timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export durable TimescaleDB raw ticks to per-item CSV files"
    )
    parser.add_argument("--postgres-dsn", default=os.environ.get("POSTGRES_DSN"))
    parser.add_argument(
        "--table-name",
        default=os.environ.get("RAW_TICK_TABLE", DEFAULT_RAW_TICK_TABLE),
    )
    parser.add_argument("--output-dir", default=str(OUTPUT_DIR))
    parser.add_argument("--batch-size", type=int, default=10_000)
    args = parser.parse_args()

    if not args.postgres_dsn:
        raise SystemExit("--postgres-dsn or POSTGRES_DSN is required")
    if args.batch_size <= 0:
        raise SystemExit("--batch-size must be positive")
    validate_table_name(args.table_name)

    import psycopg

    product_ids = sorted(get_working_set())
    print(f"Exporting {len(product_ids)} working-set products from TimescaleDB")
    print(f"{'ITEM':<36}  {'ROWS':>9}  {'FIRST':>22}  {'LAST':>22}  GAPS>30s")
    print("-" * 112)

    stats: list[ExportStats] = []
    with psycopg.connect(args.postgres_dsn) as connection:
        for product_id in product_ids:
            product_stats = write_product_csv(
                args.output_dir,
                product_id,
                iter_product_rows(
                    connection,
                    product_id,
                    args.table_name,
                    args.batch_size,
                ),
            )
            stats.append(product_stats)
            print(
                f"{product_id:<36}  {product_stats.rows:>9,}  "
                f"{_format_timestamp(product_stats.first_timestamp):>22}  "
                f"{_format_timestamp(product_stats.last_timestamp):>22}  "
                f"{product_stats.gaps or '-'}"
            )

    print("-" * 112)
    print(f"{'TOTAL':<36}  {sum(item.rows for item in stats):>9,}")
    print(f"CSVs written to {Path(args.output_dir).resolve()}/")


if __name__ == "__main__":
    main()
