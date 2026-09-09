#!/usr/bin/env python3
"""
Export stream:bazaar ticks to per-item CSVs in data/ticks/.

Derives the working set from the Stage 1 screener locked thresholds applied to
screen/snapshot.json, then reads all entries from the Redis stream, filters to
those items, and writes one sorted CSV per item.

Usage:
    python scripts/export_ticks.py [--batch-size N]

Locked thresholds (SPEC §4):
    max_spread_pct  = 0.05
    min_volume      = 100_000  (weekly buy+sell throughput)
    min_side_orders = 30       (both buy side and sell side)

Gap detection threshold: 30s (1.5× the nominal 20s tick interval).
"""

import argparse
import csv
import importlib.util
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import redis

REPO_ROOT = Path(__file__).parent.parent
STREAM_KEY = "stream:bazaar"
OUTPUT_DIR = REPO_ROOT / "data" / "ticks"
THRESHOLDS_PATH = REPO_ROOT / "data" / "thresholds.json"

# SPEC §4 locked thresholds (screener fallback when thresholds.json absent)
MAX_SPREAD_PCT = 0.05
MIN_WEEKLY_VOLUME = 100_000
MIN_SIDE_ORDERS = 30

# Flag gaps larger than 1.5× the nominal 20s poll interval
GAP_THRESHOLD_MS = 30_000

CSV_FIELDS = [
    "product_id",
    "buy_price",
    "sell_price",
    "buy_volume",
    "sell_volume",
    "buy_orders",
    "sell_orders",
    "timestamp",
]


def _load_screener():
    spec_path = REPO_ROOT / "screen" / "screener.py"
    spec = importlib.util.spec_from_file_location("screener", spec_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def get_working_set() -> set:
    """Return the working set of product IDs.

    Priority:
      1. data/thresholds.json — authoritative post-signal-filter set produced by
         compute_thresholds.py. Used once that file exists.
      2. Screener fallback — SPEC §4 locked thresholds applied to snapshot.json,
         used on first export before thresholds.json has been generated.
    """
    if THRESHOLDS_PATH.exists():
        with open(THRESHOLDS_PATH) as f:
            thresholds = json.load(f)
        return set(thresholds.keys())

    screener = _load_screener()
    snapshot_path = REPO_ROOT / "screen" / "snapshot.json"
    data = screener.load_snapshot(str(snapshot_path))
    metrics = screener.compute_metrics(data)
    filtered = screener.screen(
        metrics,
        min_weekly_volume=MIN_WEEKLY_VOLUME,
        max_spread_pct=MAX_SPREAD_PCT,
        min_side_orders=MIN_SIDE_ORDERS,
    )
    return {m.product_id for m in filtered}


def _fmt_ts(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Export stream:bazaar ticks to CSV")
    parser.add_argument(
        "--batch-size",
        type=int,
        default=10_000,
        help="Entries per XRANGE call (default: 10,000)",
    )
    args = parser.parse_args()

    working_set = get_working_set()
    n_working = len(working_set)
    print(f"Working set: {n_working} items (SPEC §4 thresholds applied to snapshot.json)")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    r = redis.Redis(decode_responses=True)

    # Read stream in batches, filter to working set as we go.
    ticks_by_item: dict[str, list] = defaultdict(list)
    total_read = 0
    total_matched = 0
    cursor = "-"

    print("\nScanning stream:bazaar ...", file=sys.stderr)
    while True:
        entries = r.xrange(STREAM_KEY, min=cursor, count=args.batch_size)
        if not entries:
            break

        for entry_id, fields in entries:
            total_read += 1
            pid = fields.get("product_id", "")
            if pid not in working_set:
                continue
            tick = json.loads(fields["data"])
            ticks_by_item[pid].append(tick)
            total_matched += 1

        cursor = f"({entries[-1][0]}"  # exclusive: start next batch after this entry

        if total_read % 500_000 == 0:
            pct = total_read / 5_000_000 * 100
            print(
                f"  {total_read:>9,} read  {total_matched:>7,} matched  ({pct:.0f}%)",
                file=sys.stderr,
            )

    print(
        f"  Done: {total_read:,} stream entries read, {total_matched:,} matched\n",
        file=sys.stderr,
    )

    # Sort, write CSVs, and collect stats.
    total_rows = 0
    items_with_gaps: list[tuple] = []

    print(f"{'ITEM':<36}  {'ROWS':>7}  {'FIRST':>22}  {'LAST':>22}  GAPS>30s")
    print("-" * 110)

    for pid in sorted(ticks_by_item.keys()):
        ticks = sorted(ticks_by_item[pid], key=lambda t: t["timestamp"])

        out_path = OUTPUT_DIR / f"{pid}.csv"
        with open(out_path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(ticks)

        n = len(ticks)
        total_rows += n

        ts_first = ticks[0]["timestamp"]
        ts_last = ticks[-1]["timestamp"]

        gaps = []
        for i in range(1, len(ticks)):
            gap_ms = ticks[i]["timestamp"] - ticks[i - 1]["timestamp"]
            if gap_ms > GAP_THRESHOLD_MS:
                gaps.append((ticks[i - 1]["timestamp"], gap_ms))

        gap_tag = f"{len(gaps)}" if gaps else "-"
        print(
            f"{pid:<36}  {n:>7,}  {_fmt_ts(ts_first)}  {_fmt_ts(ts_last)}  {gap_tag}"
        )

        if gaps:
            items_with_gaps.append((pid, gaps))

    print("-" * 110)
    print(f"{'TOTAL':<36}  {total_rows:>7,}")

    if items_with_gaps:
        print(f"\n=== Gap detail (intervals > {GAP_THRESHOLD_MS // 1000}s) ===")
        for pid, gaps in items_with_gaps:
            print(f"\n  {pid}  ({len(gaps)} gaps)")
            for gap_start_ms, gap_ms in gaps[:10]:
                print(
                    f"    {_fmt_ts(gap_start_ms)}  →  +{gap_ms / 1000:.0f}s"
                )
            if len(gaps) > 10:
                print(f"    ... and {len(gaps) - 10} more")
    else:
        print("\nNo gaps > 30s detected.")

    print(f"\nCSVs written to {OUTPUT_DIR}/")


if __name__ == "__main__":
    main()
