# July v1 evidence

From the Flip Lab root with the original Python environment active, run

```sh
python -m scripts.audit_v1 "$HOME/skyblocktrader" artifacts/phase0/audit
```

The original working tree must be clean at the recorded commit, with the private, Git-ignored CSVs, fitted artifacts and original leaderboard. The script copies all selected input files to `frozen/`, runs the unmodified leaderboard against the originals, and requires identical relative names and SHA-256 hashes for the complete `reproduced/` tree. The full local copy is in `artifacts/phase0/audit/`. A fresh Git clone alone lacks those input files. The recorded manifest command assumes the original working directory and an output path relative to it. The script redirects only the output location. The local `frozen/artifacts/models/*/metadata.json` files specify the split boundaries, seven features, hyperparameters, thresholds, diagnostics and run IDs. The model text is preserved for provenance. Assembly consumes the predictions and metadata.

- [load_raw_ticks](../../features/backfill.py) keeps the first row at each sorted timestamp. [assemble_item](../../leaderboard/assemble.py) starts at the metadata test start, continuing to CSV end even past the final prediction. There is no minimum attempt gate. Plain always emits flat. ML uses the saved class directly with no confidence threshold. The separate momentum baseline needs a positive five-row midpoint change.
- [simulate_trade](../../backtest/engine.py) uses quick-status price proxies. A lower or equal future bid proxy, then a higher or equal future ask proxy, suffice. Both legs independently inspect rows +1 to +5. Profit on completion is posted ask × 0.9875 minus posted bid. Failed legs get zero including zero carrying cost. No terminal liquidation occurs.
- [run_backtest](../../backtest/runner.py) skips one row for down and for a failed buy, even if that buy looked ahead five rows. A failed exit resumes at buy index + 6. Success resumes at sell index + 1. [Metrics](../../backtest/metrics.py) include failures in attempts, equity and Sharpe-like calculations, and only completed trades in hit rate. Ranking by Sharpe-like differs from the net-profit comparison here.
- [Sensitivity script](../../scripts/audit_v1.py) changes only entry eligibility and/or segment boundaries. The 60 s split is a historical sensitivity check, independent of the new collector. Segments cut off open trades using original timeout accounting. Results are descriptive, with no claim of statistical independence.
- The separate September [report](../baseline_7feature.json) matched the prior rerun SHA-256 `8536fa5c3d160b410c443e31523323a689a56dfda40a75730ba3834749250ff4`. Its [protocol](../evaluation_protocol.json) uses two-hour bars, five-row purges and a three-hour gap threshold.

The matched timestamps can depend on future label availability. This is a retrospective sensitivity analysis, not an implementable entry rule. All controls keep v1’s posted-price, timeout and no-inventory conventions.

The preservation check also reproduced all 22 files from the copied input directory. From the project root, with the original code path in PYTHONPATH, run

```sh
cd artifacts/phase0/audit/frozen
PYTHONPATH="$HOME/skyblocktrader" python -m leaderboard.assemble --output-dir ../from-frozen --horizon-ticks 5 --sell-tax-pct 0.0125
diff -qr ../from-frozen ../reproduced
```
