#!/usr/bin/env python3
"""
Tradability screener for Hypixel SkyBlock Bazaar items.

Stage 1 of the ML trading platform (Section 4, SPEC.md).
Ranks all bazaar items and filters to a tradable working set.

Usage:
    python screener.py                          # fetch live, show distributions only
    python screener.py --save snapshot.json     # fetch live and save snapshot
    python screener.py --data snapshot.json     # use saved snapshot
    python screener.py --data snapshot.json --min-volume 500000 --max-spread-pct 0.05 --top 20

Run without threshold flags first to see empirical distributions, then
pick thresholds based on the data.

Spec note: SPEC.md Section 3 defines spread = sell_price - buy_price, which
is always negative (sell_price < buy_price per Section 2). Implemented here as
buy_price - sell_price (the positive bid-ask spread). Flag this to the user.
"""

import argparse
import json
import statistics
import sys
import urllib.request
from dataclasses import dataclass
from typing import Optional

BAZAAR_API_URL = "https://api.hypixel.net/skyblock/bazaar"


@dataclass
class ItemMetrics:
    product_id: str
    buy_price: float
    sell_price: float
    mid_price: float
    spread: float        # buy_price - sell_price (positive)
    spread_pct: float    # spread / mid_price
    weekly_volume: int   # buyMovingWeek + sellMovingWeek (throughput proxy)
    buy_orders: int
    sell_orders: int


def fetch_bazaar() -> dict:
    with urllib.request.urlopen(BAZAAR_API_URL, timeout=15) as resp:
        return json.loads(resp.read())


def load_snapshot(path: str) -> dict:
    with open(path) as f:
        return json.load(f)


def compute_metrics(data: dict) -> list[ItemMetrics]:
    """Extract and compute per-item screening metrics from raw API response."""
    results = []
    for product_id, product in data.get("products", {}).items():
        qs = product.get("quick_status", {})
        buy_price = float(qs.get("buyPrice", 0))
        sell_price = float(qs.get("sellPrice", 0))
        if buy_price <= 0 or sell_price <= 0 or buy_price < sell_price:
            continue
        mid_price = (buy_price + sell_price) / 2.0
        spread = buy_price - sell_price
        spread_pct = spread / mid_price
        weekly_volume = int(qs.get("buyMovingWeek", 0)) + int(qs.get("sellMovingWeek", 0))
        results.append(ItemMetrics(
            product_id=product_id,
            buy_price=buy_price,
            sell_price=sell_price,
            mid_price=mid_price,
            spread=spread,
            spread_pct=spread_pct,
            weekly_volume=weekly_volume,
            buy_orders=int(qs.get("buyOrders", 0)),
            sell_orders=int(qs.get("sellOrders", 0)),
        ))
    return results


def print_distribution(values: list[float], label: str, n_buckets: int = 12) -> None:
    if not values:
        print(f"  {label}: no data")
        return
    lo, hi = min(values), max(values)
    sorted_vals = sorted(values)
    n = len(values)
    p10 = sorted_vals[int(n * 0.10)]
    p25 = sorted_vals[int(n * 0.25)]
    p50 = sorted_vals[int(n * 0.50)]
    p75 = sorted_vals[int(n * 0.75)]
    p90 = sorted_vals[int(n * 0.90)]
    mean = statistics.mean(values)

    print(f"\n  {label}  [n={n}]")
    print(f"    min={lo:.4g}  p10={p10:.4g}  p25={p25:.4g}  p50={p50:.4g}"
          f"  mean={mean:.4g}  p75={p75:.4g}  p90={p90:.4g}  max={hi:.4g}")

    if lo == hi:
        return
    bucket_width = (hi - lo) / n_buckets
    counts = [0] * n_buckets
    for v in values:
        idx = min(int((v - lo) / bucket_width), n_buckets - 1)
        counts[idx] += 1
    max_count = max(counts)
    bar_width = 35
    for i, c in enumerate(counts):
        b_lo = lo + i * bucket_width
        b_hi = b_lo + bucket_width
        bar = "#" * int(c / max_count * bar_width)
        print(f"    [{b_lo:>12.4g}, {b_hi:>12.4g})  {bar:<35}  {c:>4}")


def screen(
    metrics: list[ItemMetrics],
    min_weekly_volume: Optional[int] = None,
    max_spread_pct: Optional[float] = None,
    min_price: Optional[float] = None,
    min_side_orders: Optional[int] = None,
    top_n: Optional[int] = None,
) -> list[ItemMetrics]:
    """Filter metrics by thresholds and rank survivors."""
    filtered = metrics
    if min_price is not None:
        filtered = [m for m in filtered if m.mid_price >= min_price]
    if min_weekly_volume is not None:
        filtered = [m for m in filtered if m.weekly_volume >= min_weekly_volume]
    if max_spread_pct is not None:
        filtered = [m for m in filtered if m.spread_pct <= max_spread_pct]
    if min_side_orders is not None:
        # Both sides must meet the minimum — asymmetric thin books (e.g. 712 buy / 10 sell)
        # make the fill-simulation's optimistic queue assumption especially unreliable.
        filtered = [m for m in filtered
                    if m.buy_orders >= min_side_orders and m.sell_orders >= min_side_orders]

    # Rank: sort by spread_pct ascending (tighter spread first), break ties by volume descending.
    # Composite score deliberately simple until we have empirical data to justify weighting.
    filtered.sort(key=lambda m: (m.spread_pct, -m.weekly_volume))

    if top_n is not None:
        filtered = filtered[:top_n]
    return filtered


def print_table(items: list[ItemMetrics]) -> None:
    header = (
        f"{'#':>4}  {'ITEM':<36}  {'mid_price':>12}  {'spread_pct':>10}"
        f"  {'weekly_vol':>12}  {'buy_ord':>7}  {'sell_ord':>8}"
    )
    print(header)
    print("-" * len(header))
    for rank, m in enumerate(items, 1):
        print(
            f"{rank:>4}  {m.product_id:<36}  {m.mid_price:>12.2f}  {m.spread_pct:>10.4f}"
            f"  {m.weekly_volume:>12,}  {m.buy_orders:>7}  {m.sell_orders:>8}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Tradability screener for Hypixel SkyBlock Bazaar"
    )
    parser.add_argument("--data", metavar="FILE",
                        help="Load from saved JSON snapshot instead of live API")
    parser.add_argument("--save", metavar="FILE",
                        help="Save live API response to FILE")
    parser.add_argument("--min-volume", type=int, default=None,
                        help="Min weekly volume (buy+sell throughput, items/week)")
    parser.add_argument("--max-spread-pct", type=float, default=None,
                        help="Max spread_pct (e.g. 0.05 = 5%%)")
    parser.add_argument("--min-price", type=float, default=None,
                        help="Min mid_price in coins")
    parser.add_argument("--min-side-orders", type=int, default=None,
                        help="Min active orders on EACH side of the book (buy AND sell)")
    parser.add_argument("--top", type=int, default=None,
                        help="Show top N items after filtering (default: all)")
    args = parser.parse_args()

    if args.data:
        print(f"Loading snapshot: {args.data}", file=sys.stderr)
        data = load_snapshot(args.data)
    else:
        print("Fetching live Bazaar data ...", file=sys.stderr)
        data = fetch_bazaar()
        if not data.get("success"):
            print("ERROR: API returned success=false", file=sys.stderr)
            sys.exit(1)

    if args.save:
        with open(args.save, "w") as f:
            json.dump(data, f)
        print(f"Snapshot saved to {args.save}", file=sys.stderr)

    metrics = compute_metrics(data)
    print(f"\nItems parsed: {len(metrics)}")

    # Always print distributions first — thresholds must be chosen empirically.
    print("\n=== Distributions (unfiltered) ===")
    print_distribution([m.spread_pct for m in metrics], "spread_pct")
    print_distribution([m.weekly_volume / 1e6 for m in metrics], "weekly_volume (millions/week)")
    print_distribution([m.mid_price for m in metrics], "mid_price (coins)")

    has_filters = any([args.min_volume, args.max_spread_pct, args.min_price,
                       args.min_side_orders, args.top])
    if not has_filters:
        print(
            "\n(No threshold flags set — showing full ranked list. "
            "Use --min-volume / --max-spread-pct / --min-price / --top to filter.)\n"
        )

    filtered = screen(
        metrics,
        min_weekly_volume=args.min_volume,
        max_spread_pct=args.max_spread_pct,
        min_price=args.min_price,
        min_side_orders=args.min_side_orders,
        top_n=args.top,
    )

    label = f"Filtered results ({len(filtered)} items)" if has_filters else f"All items ranked ({len(filtered)} items)"
    print(f"\n=== {label} ===\n")
    print_table(filtered)


if __name__ == "__main__":
    main()
