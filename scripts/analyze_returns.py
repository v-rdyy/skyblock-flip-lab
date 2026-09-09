#!/usr/bin/env python3
"""
Compute 5-tick mid-price return distribution from exported CSVs.

Reads data/ticks/*.csv (one file per item, sorted by timestamp),
computes the absolute percentage change in mid_price over every
consecutive 5-tick window, and reports the distribution stats
needed to choose flat_band_pct (SPEC §7 open item).

Also reports per-item stats and what fraction of 5-tick windows
span a gap > 60s (those will produce None features at runtime
once gap-awareness is active).

Usage:
    python scripts/analyze_returns.py
    python scripts/analyze_returns.py --gap-threshold 60
"""

import argparse
import csv
import math
import sys
from pathlib import Path

DATA_DIR = Path(__file__).parent.parent / "data" / "ticks"


def _percentile(sorted_vals: list, p: float) -> float:
    n = len(sorted_vals)
    idx = min(int(n * p), n - 1)
    return sorted_vals[idx]


def stats(values: list) -> dict:
    n = len(values)
    if n == 0:
        return {}
    sv = sorted(values)
    mean = sum(values) / n
    variance = sum((v - mean) ** 2 for v in values) / n
    return {
        "n": n,
        "mean": mean,
        "std": math.sqrt(variance),
        "p25": _percentile(sv, 0.25),
        "p50": _percentile(sv, 0.50),
        "p75": _percentile(sv, 0.75),
        "p90": _percentile(sv, 0.90),
        "p99": _percentile(sv, 0.99),
    }


def fmt(s: dict) -> str:
    if not s:
        return "(no data)"
    return (
        f"n={s['n']:>7,}  mean={s['mean']:.4%}  std={s['std']:.4%}  "
        f"p25={s['p25']:.4%}  p50={s['p50']:.4%}  "
        f"p75={s['p75']:.4%}  p90={s['p90']:.4%}  p99={s['p99']:.4%}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="5-tick return distribution from CSVs")
    parser.add_argument(
        "--gap-threshold",
        type=int,
        default=60,
        help="Flag 5-tick windows where any adjacent tick gap exceeds this many seconds (default: 60)",
    )
    args = parser.parse_args()
    gap_threshold_ms = args.gap_threshold * 1000

    csv_paths = sorted(DATA_DIR.glob("*.csv"))
    if not csv_paths:
        print(f"No CSVs found in {DATA_DIR}", file=sys.stderr)
        sys.exit(1)

    all_abs_returns: list[float] = []
    all_abs_returns_no_gap: list[float] = []
    total_windows = 0
    total_gapped_windows = 0

    print(f"{'ITEM':<36}  {'n_windows':>9}  {'pct_gapped':>10}  {'p50':>8}  {'p75':>8}  {'p90':>8}")
    print("-" * 90)

    for path in csv_paths:
        pid = path.stem
        rows = []
        with open(path) as f:
            reader = csv.DictReader(f)
            for row in reader:
                rows.append({
                    "mid": (float(row["buy_price"]) + float(row["sell_price"])) / 2.0,
                    "ts": int(row["timestamp"]),
                })

        if len(rows) < 6:
            continue

        abs_returns: list[float] = []
        abs_returns_clean: list[float] = []
        n_gapped = 0

        for i in range(len(rows) - 5):
            mid_now = rows[i]["mid"]
            mid_future = rows[i + 5]["mid"]
            if mid_now <= 0:
                continue

            abs_ret = abs(mid_future - mid_now) / mid_now
            abs_returns.append(abs_ret)

            # Check if any adjacent gap within [i, i+5] exceeds threshold
            max_gap = max(
                rows[j + 1]["ts"] - rows[j]["ts"] for j in range(i, i + 5)
            )
            if max_gap > gap_threshold_ms:
                n_gapped += 1
            else:
                abs_returns_clean.append(abs_ret)

        all_abs_returns.extend(abs_returns)
        all_abs_returns_no_gap.extend(abs_returns_clean)
        total_windows += len(abs_returns)
        total_gapped_windows += n_gapped

        sv = sorted(abs_returns)
        p50 = _percentile(sv, 0.50)
        p75 = _percentile(sv, 0.75)
        p90 = _percentile(sv, 0.90)
        pct_gapped = n_gapped / len(abs_returns) if abs_returns else 0.0

        print(
            f"{pid:<36}  {len(abs_returns):>9,}  {pct_gapped:>9.1%}  "
            f"{p50:>8.4%}  {p75:>8.4%}  {p90:>8.4%}"
        )

    print("-" * 90)
    pct_gapped_total = total_gapped_windows / total_windows if total_windows else 0

    print(f"\n=== Aggregate across all items ===")
    print(f"All windows (including gapped):")
    print(f"  {fmt(stats(all_abs_returns))}")
    print(f"\nGap-clean windows only (gap ≤ {args.gap_threshold}s)  [{pct_gapped_total:.1%} excluded]:")
    print(f"  {fmt(stats(all_abs_returns_no_gap))}")
    print(f"\nTotal 5-tick windows: {total_windows:,}  gapped: {total_gapped_windows:,}  ({pct_gapped_total:.1%})")


if __name__ == "__main__":
    main()
