"""Report the first 48 elapsed hours of a Phase 0 archive, including downtime."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import gzip
import json
import math
from pathlib import Path
import time
import zlib

PERIOD = 60_000
WINDOW = 48 * 60 * PERIOD
MAX_GAP = 90_000
MAX_AGE = 120_000


def utc(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds")


def verify(path, row):
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            obj = json.load(f)
        return (obj["source"] == "hypixel_bazaar_v2"
                and obj["received_at_ms"] == row["receipt_ms"]
                and obj["payload"]["success"] is True
                and obj["payload"]["lastUpdated"] == row["source_ms"]
                and len(obj["payload"]["products"]) == row["products"])
    except (OSError, EOFError, zlib.error, ValueError, KeyError, TypeError):
        return False


def summarize(rows, now, archive=None, deep=False):
    rows = sorted(rows, key=lambda r: r["started_ms"])
    if not rows or rows[0]["started_ms"] > now:
        raise ValueError("No polls yet")
    start = rows[0]["started_ms"]
    end = min(start + WINDOW, now)
    elapsed = end - start
    started = [r for r in rows if r["started_ms"] < end]
    done = [r for r in started if r["completed_ms"] is not None and r["completed_ms"] < end]
    complete = elapsed == WINDOW
    statuses = Counter(r["status"] for r in done)
    verified, broken = [], []
    for row in done:
        if row["status"] not in ("saved", "stale"):
            continue
        if archive is not None:
            path = archive / f"{row['source_ms']}.json.gz"
            if not path.is_file() or (deep and not verify(path, row)):
                broken.append(row["source_ms"])
                continue
        verified.append(row)
    slots = elapsed // PERIOD
    def covered(records):
        return len({(r["started_ms"] - start) // PERIOD for r in records
                    if r["started_ms"] < start + slots * PERIOD})
    fresh = [r for r in verified if r["status"] == "saved"]
    # A feed is usable only after receipt, until the SOURCE timestamp ages out.
    # Merge these intervals. Duplicate polls never extend freshness.
    until, fresh_ms = start, 0
    for row in verified:
        left = max(row["receipt_ms"], until)
        right = min(end, row["source_ms"] + MAX_AGE)
        fresh_ms += max(0, right - left)
        until = max(until, right)
    unknown = (verified[0]["receipt_ms"] if verified else end) - start
    gaps = []
    steps = []
    for a, b in zip(verified, verified[1:]):
        ds = b["source_ms"] - a["source_ms"]
        dr = b["receipt_ms"] - a["receipt_ms"]
        steps.append((ds, dr))
        if max(ds, dr) > MAX_GAP:
            gaps.append(dict(after=utc(a["receipt_ms"]), before=utc(b["receipt_ms"]),
                             source_ms=ds, receipt_ms=dr))
    tail = end - (verified[-1]["receipt_ms"] if verified else start)
    ages = sorted(r["receipt_ms"] - r["source_ms"] for r in verified)
    return dict(start=utc(start), as_of=utc(end), target_end=utc(start + WINDOW),
                complete=complete, elapsed_ms=elapsed, closed_slots=slots,
                starts=len(started), completed=len(done), unfinished=len(started)-len(done),
                completed_slots=covered(done), fresh_slots=covered(fresh),
                statuses=dict(statuses), distinct_archives=len(verified), bad_files=broken,
                deep_verified=deep and archive is not None,
                unknown_ms=unknown, fresh_ms=fresh_ms, stale_ms=elapsed-fresh_ms-unknown,
                p95_age_ms=ages[math.ceil(len(ages)*0.95)-1] if ages else None,
                max_source_step_ms=max((ds for ds, dr in steps), default=0),
                max_receipt_step_ms=max((dr for ds, dr in steps), default=0),
                gaps=gaps, tail_ms=tail, open_gap=tail > MAX_GAP,
                min_products=min((r["products"] for r in verified), default=0),
                max_products=max((r["products"] for r in verified), default=0))


def markdown(s):
    n = s["closed_slots"]
    def fraction(k):
        return f"{k:,} / {n:,} ({k/n:.2%})" if n else "No full minutes yet"
    def seconds(ms):
        return "—" if ms is None else f"{ms/1000:,.3f} s"
    status = "Window elapsed" if s["complete"] else "Interim"
    counts = s["statuses"]
    text = f"""# Bazaar feed coverage • {status}

Window starts {s['start']} UTC and ends {s['target_end']} UTC.
Observed through {s['as_of']} UTC. {n:,} of 2,880 one-minute slots have elapsed.

| Measurement | Observed |
|---|---:|
| Polls started / completed / unfinished at cutoff | {s['starts']} / {s['completed']} / {s['unfinished']} |
| Full minutes with a completed poll, including errors | {fraction(s['completed_slots'])} |
| Full minutes with a distinct fresh archive | {fraction(s['fresh_slots'])} |
| Distinct available archives, including stale | {s['distinct_archives']} |
| Missing or invalid files | {len(s['bad_files'])} |
| Integrity check | {'Full gzip and envelope' if s['deep_verified'] else 'File presence only'} |
| Products per snapshot, min to max | {s['min_products']} to {s['max_products']} |
| Duplicates / late / stale receipts | {counts.get('duplicate',0)} / {counts.get('late',0)} / {counts.get('stale',0)} |
| HTTP 429 / other errors | {counts.get('throttled',0)} / {counts.get('error',0)} |
| Fresh time | {seconds(s['fresh_ms'])} |
| Stale time after first receipt | {seconds(s['stale_ms'])} |
| Time awaiting first usable archive file | {seconds(s['unknown_ms'])} |
| Source age at receipt, p95 | {seconds(s['p95_age_ms'])} |
| Largest source / receipt interval | {seconds(s['max_source_step_ms'])} / {seconds(s['max_receipt_step_ms'])} |
| Closed gaps over 90 s | {len(s['gaps'])} |
| Time since last receipt / open gap | {seconds(s['tail_ms'])} / {'yes' if s['open_gap'] else 'no'} |

Slots use poll start time. Current partial minutes are excluded from percentages. Wall time includes outages, retries and laptop sleep. A snapshot counts as fresh from receipt until 120 seconds after its source time. A gap occurs if either clock advances more than 90 seconds between distinct increasing snapshots. The gap list covers the first ten events below. JSON retains every gap. No per-item fill or price-side validation is implied.
"""
    for gap in s["gaps"][:10]:
        text += f"\n- {gap['after']} to {gap['before']} · source {seconds(gap['source_ms'])}, receipt {seconds(gap['receipt_ms'])}"
    return text+"\n"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--watch", action="store_true", help="Refresh until the first 48 hours elapse")
    p.add_argument("--verify", action="store_true", help="Decompress and check even during partial runs")
    args = p.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    while True:
        paths = sorted((args.archive / "polls").glob("*.json"))
        if not paths:
            if not args.watch:
                raise SystemExit("No poll logs yet")
            time.sleep(5)
            continue
        start = int(paths[0].stem)
        now = time.time_ns() // 1_000_000
        rows = [json.loads(f.read_text()) for f in paths if int(f.stem) < start+WINDOW]
        result = summarize(rows, now, args.archive, args.verify or now >= start + WINDOW)
        for name, data in [("coverage-48h.json", json.dumps(result, indent=2)+"\n"),
                           ("coverage-48h.md", markdown(result))]:
            target = args.output / name
            temp = target.with_suffix(target.suffix + ".tmp")
            temp.write_text(data)
            temp.replace(target)
        if not args.watch or result["complete"]:
            print(markdown(result))
            break
        time.sleep(60)


if __name__ == "__main__":
    main()
