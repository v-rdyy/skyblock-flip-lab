# Did the original ML filter lose to plain flipping on 19 of 20 items?

**Yes, on the July leaderboard. When both strategies get the same entry opportunities, ML loses on nine items, ties on eleven and wins on none.** The filter showed no advantage in this sample. Matching uses future label availability, so this comparison is retrospective.

## Evidence • 25 December 2026

I reran the original leaderboard at commit `74e1190` with its raw tick CSVs, saved model metadata and held-out predictions from July 2–3 UTC. Both summary files and all 20 item histories matched the August artifacts byte for byte. This reproduces the trading evaluation from frozen predictions. No model was retrained. Mean item macro-F1 was 0.2512.

| July protocol | ML wins / ties / losses | ML / plain attempts | ML minus plain, coins |
|---|---:|---:|---:|
| Original | 1 / 0 / 19 | 1,723 / 3,660 | −14,422,275 |
| Same eligible timestamps | 0 / 11 / 9 | 1,723 / 2,062 | −1,920,420 |
| Split on gaps over 60 s only | 1 / 0 / 19 | 1,729 / 4,827 | −10,320,594 |
| Both controls | 0 / 11 / 9 | 1,729 / 2,073 | −2,049,519 |

The comparison uses per-item simulated net coin profit. Summing single units across differently priced items illustrates sensitivity only. It does not measure a funded portfolio return.

## What changed the answer

The original runner gave plain flipping all 12,655 held-out item timestamps. It treated 6,275 missing ML predictions as “down,” blocking entry. Matching permits both to start only on the 6,380 prediction timestamps and keeps every intervening quote for fills. On ten items the model never predicted down. BOOSTER_COOKIE’s only down arrived while a prior order was pending. [All eleven trade histories matched](phase0/july_findings.md). Even the original sole winner, ENCHANTED_DIAMOND_BLOCK, predicted flat all 319 times. It lost 3,378 coins versus plain’s 25,079 loss.

The later [two-hour Coflnet study](baseline_7feature.md) used different data and walk-forward tests. Its separate result of 6 wins, 3 ties and 11 losses also reproduces. My first audit covered only that study.

## What v1 counted as a fill

The runner sorts and deduplicates timestamps. Up or flat posts one unit at the current sell-price proxy. Any of the next five rows at or below it buys the unit at the posted price. The buy row’s buy-price proxy sets the ask. Any of the next five rows at or above it sells at that ask, less 1.25% tax. Equality suffices. Neither test requires a trade or an opposite-side cross. There is no queue, partial size, latency, slippage or capital constraint.

A missed buy retries next row. A sale resumes after exit. A missed sale skips the exit window and erases the inventory at zero P&L, affecting 210 ML and 532 plain positions. The original windows bridge outages and truncate at sample end. **The next question is how much apparent profit survives realistic execution.** This study cannot establish actual fills.

[Per-item comparisons](phase0/sensitivity.csv) · [Exact leaderboard](phase0/leaderboard.json) · [Settings and file hashes](phase0/manifest.json) · [Reproduction and code trace](phase0/README.md)
