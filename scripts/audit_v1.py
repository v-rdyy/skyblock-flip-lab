"""Reproduce the historical leaderboard using frozen predictions. Never fit a model."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys

REV = "74e1190a01a0fe0993ce9beed301478dab2fb2f0"
STRATEGIES = ("ml_gated", "pure_market_making")


def evaluate(item, engine, runner, matched, split):
    ticks = [engine.Tick(p["timestamp"], p["buy_price"], p["sell_price"]) for p in item["prices"]]
    predictions = {p["timestamp"]: p["prediction"] for p in item["predictions"]}
    gaps = [i for i in range(1, len(ticks)) if ticks[i].timestamp - ticks[i-1].timestamp > 60000]
    cuts = [0, *(gaps if split else []), len(ticks)]
    result = {"heldout": len(ticks), "predictions": len(predictions), "gaps": len(gaps)}
    for name, strategy in zip(("ml", "plain"), STRATEGIES):
        signals = [predictions.get(t.timestamp, "down") if name == "ml" else
                   ("flat" if not matched or t.timestamp in predictions else "down") for t in ticks]
        trades = []
        for start, end in zip(cuts, cuts[1:]):
            trades.extend(runner.run_backtest(ticks[start:end], signals[start:end],
                                              item["horizon_ticks"], item["sell_tax_pct"]))
        pnl = sum(t.net_profit for t in trades)
        if not split and not matched:
            assert pnl == item["strategies"][strategy]["metrics"]["total_net_profit"]
        result.update({name+"_attempts": len(trades), name+"_filled": sum(t.filled for t in trades),
                       name+"_exit_failures": sum(t.buy_fill_tick >= 0 and not t.filled for t in trades),
                       name+"_pnl": pnl})
    result["difference"] = result["ml_pnl"] - result["plain_pnl"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    root, out = args.original.resolve(), args.output.resolve()
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip() == REV
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], cwd=root, check=True)
    out.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(root))
    from backtest import engine, runner
    products = json.loads((root / "data/products.json").read_text())
    files = [Path("data/products.json"), Path("artifacts/models/training_summary.json")]
    for p in products:
        files.append(Path(f"data/ticks/{p}.csv"))
        files.extend(Path("artifacts/models", p, f) for f in ("metadata.json", "test_predictions.csv", "model.txt"))
    for f in files:
        dest = out / "frozen" / f
        dest.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(root / f, dest)
    command = ["-m", "leaderboard.assemble", "--output-dir", str(out / "reproduced"),
               "--horizon-ticks", "5", "--sell-tax-pct", "0.0125"]
    subprocess.run([sys.executable, *command], check=True, cwd=root,
                   env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    old, new = root / "artifacts/leaderboard", out / "reproduced"
    def hashes(directory):
        return {str(f.relative_to(directory)): hashlib.sha256(f.read_bytes()).hexdigest()
                for f in sorted(directory.rglob("*")) if f.is_file()}
    assert hashes(old) == hashes(new) and len(hashes(new)) == len(products) + 2
    manifest = {"commit": REV, "python": sys.version, "command": ["python", *command[:3], "reproduced", *command[4:]],
                "inputs": hashes(out / "frozen"), "verified_outputs": hashes(new)}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2)+"\n")
    items = [json.loads((new / "items" / (p+".json")).read_text()) for p in products]
    print("mean item macro-F1", statistics.mean(x["model_diagnostics"]["macro_f1"] for x in items))
    rows = []
    for run, matched, split in [("original", False, False), ("matched", True, False),
                                ("gap_only", False, True), ("matched_gap", True, True)]:
        records = [dict(run=run, product=i["product_id"], **evaluate(i, engine, runner, matched, split))
                   for i in items]
        rows.extend(records)
        print(run, "win/tie/loss", [sum((r["difference"] > 0)-(r["difference"] < 0) == k
                                        for r in records) for k in (1, 0, -1)])
        print({key: sum(r[key] for r in records) for key in list(records[0])[2:]})
    with (out / "sensitivity.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
