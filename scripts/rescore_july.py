"""Trace July omissions and counterfactual fills. No inference, fitting, or network."""
from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter
from pathlib import Path

from backtest.engine import Tick
from backtest.metrics import buy_and_hold_return
from backtest.runner import run_backtest
from features.backfill import load_raw_ticks
from modeling.data import CsvFeatureSource, chronological_split, relabel_rows

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "reports/phase0"
AUDIT = ROOT / "artifacts/phase0/audit"
FROZEN = AUDIT / "frozen"
TAX = 0.0125


def write_csv(path, rows):
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def full_fill(ticks, signals, delay):
    """Force one full fill per leg at v1 prices. Buy at i+delay, exit one tick later."""
    i, profits = 0, []
    while i < len(ticks):
        if signals[i] == "down":
            i += 1
            continue
        buy_row, exit_row = i + delay, i + delay + 1
        assert exit_row < len(ticks)  # Every eligible July row has ample follow-up.
        bid, ask = ticks[i].sell_price, ticks[buy_row].buy_price
        profits.append((ask - bid) - ask * TAX)
        i = exit_row + 1
    return len(profits), sum(profits)


def inspect(product, source, baseline, matched):
    model_dir = FROZEN / "artifacts/models" / product
    meta = json.loads((model_dir / "metadata.json").read_text())
    cfg = meta["model_config"]
    assert cfg["max_label_gap_ms"] == 60_000
    with (model_dir / "test_predictions.csv").open() as f:
        rows = list(csv.DictReader(f))
    predictions = {int(r["timestamp"]): r["prediction"] for r in rows}
    assert len(rows) == len(predictions) == meta["split"]["test_rows"]
    split = chronological_split(source.rows_for(product), cfg["train_fraction"],
                                cfg["validation_fraction"], cfg["purge_ticks"])
    relabeled = relabel_rows(split.test, meta["flat_band_pct"], 5, cfg["max_label_gap_ms"])
    assert [(int(r["timestamp"]), r["actual_label"]) for r in rows] == [
        (r["timestamp"], r["label_direction_5t"]) for r in relabeled]
    path = FROZEN / f"data/ticks/{product}.csv"
    raw = load_raw_ticks(path)
    ticks = [Tick(r.timestamp, r.buy_price, r.sell_price)
             for r in raw if r.timestamp >= meta["split"]["test_start_timestamp"]]
    ts = [t.timestamp for t in ticks]
    assert ts[0] == min(predictions) and ts[-11] == max(predictions)
    assert ts[:-5] == [r["timestamp"] for r in split.test if r["timestamp"] >= ts[0]]
    reasons = []
    for i, t in enumerate(ts):
        if i >= len(ts)-5:
            reason = "feature_tail"
        elif i >= len(ts)-10:
            reason = "relabel_tail"
        else:
            gap = max(ts[j+1]-ts[j] for j in range(i, i+5))
            reason = "forward_gap" if gap > cfg["max_label_gap_ms"] else "scored"
        assert (reason == "scored") == (t in predictions)
        reasons.append(dict(product=product, index=i, timestamp=t, status=reason,
                            prediction=predictions.get(t, ""),
                            max_forward_gap_ms=gap if i < len(ts)-10 else ""))
    c = Counter(r["status"] for r in reasons)
    labels = Counter(predictions.values())
    result = dict(product=product, heldout=len(ts), saved=c["scored"],
                  gap_excluded=c["forward_gap"], feature_tail=c["feature_tail"],
                  relabel_tail=c["relabel_tail"], flat=labels["flat"], up=labels["up"],
                  down=labels["down"])
    hold = buy_and_hold_return(ticks[0].buy_price, ticks[-1].sell_price, TAX)
    assert hold == baseline["strategies"]["ml_gated"]["buy_and_hold"]
    result["hold"] = hold
    trades = {}
    for name in ("plain", "ml"):
        signals = [("flat" if name == "plain" else predictions[t]) if t in predictions else "down"
                   for t in ts]
        seq = run_backtest(ticks, signals, 5, TAX)
        trades[name] = seq
        pnl = sum(t.net_profit for t in seq)
        assert pnl == float(matched[name+"_pnl"])
        result[name+"_attempts"] = len(seq)
        result[name+"_closed"] = sum(t.filled for t in seq)
        result[name+"_missed_sale"] = sum(not t.filled and t.buy_fill_tick >= 0 for t in seq)
        result[name+"_pnl"] = pnl
        for scenario, delay in (("naive", 0), ("next_tick", 1)):
            count, profit = full_fill(ticks, signals, delay)
            result[name+"_"+scenario+"_n"] = count
            result[name+"_"+scenario+"_pnl"] = profit
    result["identical_trade_history"] = trades["ml"] == trades["plain"]
    result["down_at_plain_entry"] = sum(predictions[ts[tr.entry_tick]]
                                        == "down" for tr in trades["plain"])
    assert result["identical_trade_history"] == (result["ml_pnl"] == result["plain_pnl"])
    if product == "BOOSTER_COOKIE":
        assert [i for i,t in enumerate(ts) if predictions.get(t) == "down"] == [161]
        assert any((tr.entry_tick,tr.buy_fill_tick,tr.sell_fill_tick) == (160,162,163)
                   for tr in trades["ml"])
    return result, reasons


def main():
    manifest = json.loads((REPORT / "manifest.json").read_text())
    for name, expected in manifest["inputs"].items():
        assert hashlib.sha256((FROZEN / name).read_bytes()).hexdigest() == expected
    leaderboard = json.loads((REPORT / "leaderboard.json").read_text())
    assert leaderboard["sell_tax_pct"] == TAX and leaderboard["horizon_ticks"] == 5
    original = {r["product_id"]: r for r in leaderboard["items"]}
    with (REPORT / "sensitivity.csv").open() as f:
        matched = {r["product"]: r for r in csv.DictReader(f) if r["run"] == "matched"}
    products = json.loads((FROZEN / "data/products.json").read_text())
    assert set(products) == original.keys() == matched.keys()
    source = CsvFeatureSource(FROZEN / "data/ticks")
    scores, reasons = [], []
    for product in products:
        row, trace = inspect(product, source, original[product], matched[product])
        scores.append(row)
        reasons.extend(trace)
    write_csv(REPORT / "july_rescore.csv", scores)
    write_csv(AUDIT / "eligibility.csv", reasons)
    print(Counter(r["status"] for r in reasons))
    print("ties", [r["product"] for r in scores if r["identical_trade_history"]])
    print("negative hold", sum(r["hold"]<0 for r in scores))
    for case in ("", "naive_", "next_tick_"):
        for strategy in ("plain", "ml"):
            field = strategy + "_" + case
            n = "attempts" if not case else case+"n"
            print(field, sum(r[strategy+"_"+n] for r in scores), sum(r[field+"pnl"] for r in scores),
                  "beat hold",sum(r[field+"pnl"] > r["hold"] for r in scores))
        diff = [r["ml_"+case+"pnl"]-r["plain_"+case+"pnl"] for r in scores]
        print("ML W/T/L", [sum((d>0)-(d<0)==k for d in diff) for k in (1, 0, -1)], sum(diff))


if __name__ == "__main__":
    main()
