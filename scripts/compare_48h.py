"""One local, fixed-schedule comparison from a qualifying 48-hour archive."""
from __future__ import annotations

import argparse
import fcntl
import gzip
import json
from pathlib import Path
import time
import zlib
from collections import Counter

from flip_lab.market import replay_book
from flip_lab.replay import ROOT, DEFAULT_POLICY, execute
from scripts.coverage_48h import PERIOD, WINDOW, utc, verify

HOUR = 60 * PERIOD
MODES = ("v1", "naive", "queue", "quote_crossing")
MIN_SLOTS = 2736  # 95% of 2880
POLICY = {**DEFAULT_POLICY, "quantity": 1, "price_step_millis": 0}
LIVE = ROOT / "artifacts/flip-lab/live"
OUT = ROOT / "artifacts/phase0/comparison"


def first_window(rows, now):
    """Retry on hourly boundaries if the first window misses the coverage gate."""
    first = rows[0]["started_ms"]
    for start in range(first, now-WINDOW+1, HOUR):
        end = start+WINDOW
        fresh = [r for r in rows if start <= r["started_ms"] < end
                 and r["completed_ms"] is not None and r["completed_ms"] < end
                 and r["status"] == "saved"]
        if len({(r["started_ms"]-start)//PERIOD for r in fresh}) >= MIN_SLOTS:
            return start, fresh
    return None


def read_books(archive, polls, products):
    out = {p: [] for p in products}
    for row in polls:
        path = archive / f"{row['source_ms']}.json.gz"
        with gzip.open(path, "rt", encoding="utf-8") as f:
            env = json.load(f)
        payload = env["payload"]
        if not (env["source"] == "hypixel_bazaar_v2" and payload["success"]
                and payload["lastUpdated"] == row["source_ms"]
                and env["received_at_ms"] == row["receipt_ms"]
                and len(payload["products"]) == row["products"]):
            raise ValueError(f"Invalid archive {path.name}")
        for p in products:
            book = replay_book(env, p)
            if book is not None:
                out[p].append(book)
    return out


def compare(product, decision, books):
    start = decision + POLICY["entry_delay_ms"]
    deadline = start + POLICY["horizon_ms"]
    chosen = [b for b in books if start <= b["available_at_ms"] <= deadline+POLICY["close_grace_ms"]]
    result = dict(product=product, decision_ms=decision, entry_ms=None, complete=False, gap=False)
    if not chosen or chosen[0]["available_at_ms"] > start+POLICY["max_gap_ms"]:
        return dict(result, reason="no_entry")
    result["entry_ms"] = chosen[0]["available_at_ms"]
    if not chosen[0].get("quick"):
        return dict(result, reason="missing_quick_status")
    close = next((i for i,b in enumerate(chosen) if b["available_at_ms"] >= deadline), None)
    if close is None:
        return dict(result, reason="missing_close_book")
    chosen = chosen[:close+1]
    result["gap"] = any(b[key]-a[key] > POLICY["max_gap_ms"]
                        for a,b in zip(chosen,chosen[1:]) for key in ("source_at_ms","available_at_ms"))
    request = dict(product_id=product, books=chosen, policy={**POLICY,"decision_at_ms":decision})
    outcomes = {r["mode"]: r for r in execute(request)["scenarios"] if r["mode"] in MODES}
    if set(outcomes) != set(MODES) or any(
        r["placed_at_ms"] != result["entry_ms"] or r["status"] in
        ("no_eligible_entry", "incomplete_window", "quick_status_unavailable")
        for r in outcomes.values()
    ):
        return dict(result, reason="unresolved_window")
    for mode, r in outcomes.items():
        forced = sum(f["quantity"] for f in r["fills"] if f["mechanism"]=="forced_close")
        assert r["inventory"] == r["bought"]-r["sold"]
        result[mode] = dict(bought=r["bought"], sold=r["sold"], forced=forced,
                            leftover=r["inventory"], status=r["status"],
                            cash=r["cash_coins"] if mode=="v1" else r["net_cash_change_millis"]/1000,
                            profit=(r["legacy_pnl_coins"] if mode=="v1" else
                                    None if r["inventory"] else r["closed_pnl_millis"]/1000))
    return dict(result, complete=True, reason="paired")


def metrics(rows):
    paired = [r for r in rows if r["complete"]]
    totals = {}
    for mode in MODES:
        records = [r[mode] for r in paired]
        n = len(records)
        if not n:
            continue
        totals[mode] = dict(
            n=n, buy_rate=sum(r["bought"] for r in records)/n,
            round_trip_rate=sum(r["sold"]-r["forced"] for r in records)/n,
            forced=sum(r["forced"] for r in records),
            leftover=sum(r["leftover"] for r in records),
            booked_coins=sum(r["profit"] for r in records if r["profit"] is not None),
            cash_coins=sum(r["cash"] for r in records))
    return totals


def render(summary):
    text = ["# Matched Bazaar replay", "",
            f"{summary['start']} to {summary['end']}. Fresh poll slots {summary['fresh_slots']:,}/2,880.",
            f"Paired {summary['paired']} of {summary['scheduled']} scheduled item windows. "
            f"{summary['gaps']} paired windows had a gap over 90 seconds.",
            "", "One unit per independent entry. No live orders. All figures are simulated.",
            "", "| Scenario | Booked coins | Net cash | Buy fill | Round trip before forced close | Forced sales | Units left |",
            "|---|---:|---:|---:|---:|---:|---:|"]
    for mode, m in summary["results"].items():
        text.append(f"| {mode} | {m['booked_coins']:,.3f} | {m['cash_coins']:,.3f} | "
                    f"{m['buy_rate']:.2%} | {m['round_trip_rate']:.2%} | {m['forced']} | {m['leftover']} |")
    if not summary["paired"]:
        text.append("\nNo matched outcomes available.")
    text += ["", "Booked coins use v1's original zero on exit timeout. Other modes include forced exits and exclude open positions. "
             "Net cash includes every purchase and gives no credit for unsold units. Both rates use all paired entries. "
             "Differences include pricing, timing and liquidation rules. They cannot measure actual lost profit.",
             "", "Outcome counts by reason", "", *[f"- {k} • {v}" for k,v in summary["counts"].items()]]
    return "\n".join(text)+"\n"


def run(archive, output, start, fresh, products):
    results = []
    for offset in range(47):
        decision = start+offset*HOUR
        first = decision+POLICY["entry_delay_ms"]
        last = first+HOUR+POLICY["close_grace_ms"]
        subset = [r for r in fresh if first <= r["receipt_ms"] <= last]
        books = read_books(archive, subset, products)
        results.extend(compare(p, decision, books[p]) for p in products)
    totals = metrics(results)
    summary = dict(start=utc(start), end=utc(start+WINDOW), policy=POLICY, products=products,
        fresh_slots=len({(r["started_ms"]-start)//PERIOD for r in fresh}),
        scheduled=len(results), paired=sum(r["complete"] for r in results),
        gaps=sum(r["complete"] and r["gap"] for r in results),
        counts=dict(Counter(r["reason"] for r in results)), results=totals,
        gap_free_sensitivity=metrics([r for r in results if not r["gap"]]))
    for name, data in [("entries.json", json.dumps(results,indent=2)),
                       ("comparison.json", json.dumps(summary,indent=2)),
                       ("comparison.md", render(summary))]:
        tmp = output / (name+".tmp")
        tmp.write_text(data)
        tmp.replace(output/name)
    (output/"status.json").write_text(json.dumps(dict(state="finished", end=summary["end"],
                                                    paired=summary["paired"]), indent=2))
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=LIVE)
    parser.add_argument("--output", type=Path, default=OUT)
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    lock = (args.output/".lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Comparison process already active")
        return
    products = json.loads((ROOT/"data/products.json").read_text())
    invalid = set()
    verified = set()
    while True:
        rows = [json.loads(p.read_text()) for p in sorted((args.archive/"polls").glob("*.json"))]
        now = time.time_ns()//1_000_000
        # Validate every saved file in the selected window, including the unused margins.
        # Missing or corrupt files count as missing slots. Never shift the start anchor.
        window = first_window(rows, now) if rows else None
        while window:
            for row in window[1]:
                source = row["source_ms"]
                if source not in verified and source not in invalid:
                    path = args.archive / f"{source}.json.gz"
                    if verify(path, row):
                        verified.add(source)
                    else:
                        invalid.add(source)
            bad = [r for r in window[1] if r["source_ms"] in invalid]
            if not bad:
                break
            for row in bad:
                row["status"] = "invalid"
            window = first_window(rows, now)
        if window:
            start, fresh = window
            try:
                summary = run(args.archive, args.output, start, fresh, products)
            except (OSError, RuntimeError, ValueError, EOFError, zlib.error) as exc:
                if not args.watch:
                    raise
                (args.output/"status.json").write_text(json.dumps(dict(state="retry",error=str(exc))))
                time.sleep(300)
                verified.clear()
                invalid.clear()
                continue
            print(render(summary))
            return
        status = dict(checked=utc(now), state="waiting for 48 hours and 2736 fresh slots",
                      earliest_end=utc(rows[0]["started_ms"]+WINDOW) if rows else None)
        (args.output/"status.json").write_text(json.dumps(status,indent=2))
        if not args.watch:
            print(status)
            return
        invalid.clear()
        time.sleep(300)


if __name__ == "__main__":
    main()
