# July v1 • Entry eligibility and execution audit

**On equal entry timestamps, ML beat plain flipping on zero of 20 items.** Eleven items produced identical trade records and nine lost to plain flipping. An unconditional fill assumption changed the totals substantially but produced no ML wins. These are one-unit simulations. Neither profitability nor actual execution can be inferred from July’s archive.

All original code references below are to v1 commit `74e1190`. The analysis used the preserved inputs and checked their hashes against [manifest.json](manifest.json). It reproduced every saved prediction timestamp and actual label without fitting or running a model. The original market data and prediction files referenced below are relative to the frozen input folder or the original repository. The tracked [product results](july_rescore.csv) include unrounded values.

## 1. How the strategies filled orders

- **Entry gate.** [leaderboard/assemble.py](../../leaderboard/assemble.py) lines 150, 165 and 168. Plain supplies flat at every held-out tick. ML supplies the stored prediction, defaulting to down when absent. Both call the same runner. Matching restricts new entries to saved prediction timestamps for both strategies. All intervening rows stay available for fills. Only down skips an entry, per [backtest/engine.py](../../backtest/engine.py) line 115.
- **Buy.** The bid proxy is the entry row's `sell_price`. On the first of the next five observations where `sell_price <= posted bid`, the engine buys a whole unit at the posted price. See engine lines 74, 75 and 123.
- **Sell.** The buy-fill row's `buy_price` sets the ask. From the following observation, the engine gives the sale its own five rows. The first `buy_price >= posted ask` fills at the ask. Tax is 1.25% of sale proceeds. See engine lines 94, 95, 131, 144 and [leaderboard.json](leaderboard.json) lines 2 and 1150.
- **Timeouts and timing.** Engine lines 48, 126 and 136 and [backtest/runner.py](../../backtest/runner.py) lines 81, 92, 95 and 98. An unsuccessful buy scores zero and the cursor advances one row from entry, even though the engine already inspected future rows. A failed sale scores zero, drops the purchased inventory and resumes six rows after the buy. A completed trade resumes one row after sale. Windows truncate at sample end and can span outages. In the matched run, 277 plain and 210 ML purchases timed out on exit.
- **Interpretation.** These are same-side proxy comparisons. Identical prices on three consecutive snapshots can produce a completed flip with no evidence of a trade. The simulation has no depth, queue priority, partial fills, shared capital budget or slippage.

## 2. Why all 11 ties occurred

The numbers below refer to lines in [july_rescore.csv](july_rescore.csv). Both strategies produced the identical ordered list of trade objects for each item, including failed attempts. The check is at [scripts/rescore_july.py](../../scripts/rescore_july.py) line 104. Original labels are in each product’s `artifacts/models/<product>/test_predictions.csv`, starting at line 2 and ending at line 320, fourth column.

| CSV line | Product | Flat / up / down | Attempts / completed per strategy | Explanation |
|---:|---|---:|---:|---|
| 5 | ENCHANTED_CLAY_BLOCK | 319 / 0 / 0 | 95 / 72 | Always flat |
| 6 | ENCHANTED_SNOW_BLOCK | 319 / 0 / 0 | 112 / 96 | Always flat |
| 8 | ENCHANTED_IRON_BLOCK | 319 / 0 / 0 | 109 / 99 | Always flat |
| 11 | ENCHANTED_DIAMOND_BLOCK | 319 / 0 / 0 | 101 / 80 | Always flat |
| 13 | MUTANT_NETHER_STALK | 319 / 0 / 0 | 100 / 77 | Always flat |
| 14 | GRIFFIN_FEATHER | 319 / 0 / 0 | 127 / 69 | Always flat |
| 15 | CROPIE | 319 / 0 / 0 | 108 / 100 | Always flat |
| 18 | COMPOST | 315 / 4 / 0 | 101 / 61 | Up and flat both allow entry |
| 19 | BOX_OF_SEEDS | 319 / 0 / 0 | 108 / 98 | Always flat |
| 20 | BOOSTER_COOKIE | 313 / 5 / 1 | 106 / 46 | Its single down fell inside a pending order |
| 21 | TARANTULA_SILK | 319 / 0 / 0 | 77 / 36 | Always flat |

**Correction to the first audit.** Ten items had no down predictions. COMPOST's four up predictions begin at line 35 of its prediction file. BOOSTER_COOKIE's prediction file line 47 records down at 1783020896309. Its raw CSV lines 2808, 2809, 2810 and 2811 correspond to zero-based held-out indices 160, 161, 162 and 163. The ML trade at `artifacts/leaderboard/items/BOOSTER_COOKIE.json` lines 7482, 7484 and 7490 entered at 160, bought at 162 and sold at 163. The cursor jumped to 164 without evaluating 161. The immediate-buy scenario changes that cursor path, so this tie becomes a loss.

## 3. Where the 6,275 missing predictions went

The comparison denominator starts at each product's first retained prediction and runs through the final raw row. The training export uses a smaller set.

| Classification | Product timestamps |
|---|---:|
| In leaderboard window after deduplication | 12,655 |
| Retained and scored | 6,380 |
| Forward five-row window includes an interval over 60,000 ms | 6,075 |
| Final five raw rows per item withheld by the feature processor | 100 |
| Final five remaining test rows per item lost when labeling again | 100 |

[features/backfill.py](../../features/backfill.py) lines 41 and 44 sort and deduplicate. [features/consumer.py](../../features/consumer.py) line 311 requires five future ticks before emitting a feature row. [modeling/data.py](../../modeling/data.py) lines 75, 85, 121, 128 and 168 split chronologically and then require five future **feature rows** and a clean forward window. [modeling/train.py](../../modeling/train.py) lines 285, 302, 312 and 333 show that only relabeled rows are predicted and saved. The split purges affect training and validation, not these missing held-out rows.

For example, `artifacts/models/BOOSTER_COOKIE/metadata.json` lines 53, 66, 67 and 68 set the gap filter and recorded test bounds. In `data/ticks/BOOSTER_COOKIE.csv` lines 2653 and 2654, the gap is 959,995 ms. This invalidates the five starting rows immediately before that jump. The first two predictions, lines 2 and 3, therefore jump from raw line 2648 to 2654. The data establish when observations were absent, without identifying the underlying network or machine failure.

Nineteen items had 304 exclusions from gaps plus ten tail rows each. TARANTULA_SILK had 299 plus ten. Every item retained 319 predictions. [Reconstruction](../../scripts/rescore_july.py) lines 57, 64 and 75 check every label, boundary and timestamp. Since the filter depends on future outages, this is a retrospective sensitivity analysis. A live decision cannot know whether its future label will be available.

## 4. Buy-and-hold

**The July files do not substantiate 13 of 22.** [data/products.json](../../data/products.json) contains 20 product names between its opening and closing brackets. The leaderboard and frozen model folders agree, as checked at [rescore_july.py](../../scripts/rescore_july.py) line 125. The original data folder has other raw items with no matching held-out prediction files. No additional products were selected after seeing the outcomes.

The first eligible timestamp is already the first raw row of this comparison. Keep the original final raw row for liquidation. [leaderboard/assemble.py](../../leaderboard/assemble.py) lines 80 and 81 and [backtest/metrics.py](../../backtest/metrics.py) line 75 define one instant purchase at the first buy price and one instant sale at the last sell price, net of 1.25% tax. Both matched strategies beat that benchmark on 20/20 items. Holding lost money on every item. ML made no attempts on ENCHANTED_SLIME_BLOCK and lost 3,378 coins on ENCHANTED_DIAMOND_BLOCK, yet beat holding on both. See results lines 2 and 11. A passive position and repeated flips have very different turnover and accounting.

## 5. Matched execution sensitivity

| Rule | Plain attempts | ML attempts | Plain net coins | ML net coins | ML wins / ties / losses |
|---|---:|---:|---:|---:|---:|
| Original v1 fill logic | 2,062 | 1,723 | 25,383,866 | 23,463,445 | 0 / 11 / 9 |
| Naive full buy now, full sale next row | 3,320 | 2,739 | 98,524,305 | 88,613,286 | 0 / 10 / 10 |
| Naive full buy next row, full sale one row later | 2,300 | 1,904 | 67,534,043 | 60,857,822 | 0 / 11 / 9 |
| Queue | — | — | — | — | Missing price-level size and queue information |
| Quote crossing | — | — | — | — | Missing opposing best quotes and displayed size |

Both naive cases use v1’s aggregate posted-price proxies, one unit, original tax and one active order per product. Neither requires a later price test. The immediate case borrows the timing of [Flip Lab replay](../../ingest/src/replay.rs) lines 270, 430, 445 and 459. The delayed case retains the earliest permitted v1 fill tick on each leg. The sale limit is set from the buy-fill row in both. The cursor resumes after the sale, so changing timing also changes turnover. These are conditional calculations on July prices, not order-book replays. Sums across differently priced items are descriptive and have no shared portfolio denominator. Compare [rescore_july.py](../../scripts/rescore_july.py) lines 30, 37, 39, 41, 90 and 100.

[ingest/src/tick.rs](../../ingest/src/tick.rs) lines 8, 20 and 31 and the July CSV header at line 1 show product-level quick status. [Hypixel’s API reference](https://api.hypixel.net/#tag/SkyBlock/paths/~1v2~1skyblock~1bazaar/get) describes volume-weighted prices and side totals. No sequence of matching July book levels was found. The standalone screener snapshot is from June 26. [Flip Lab replay](../../ingest/src/replay.rs) lines 209, 286, 294, 317 and 328 require information the CSV does not contain. Even for one unit, a weighted price cannot identify every best-quote cross. No side total was used as a queue or price-level quantity. Missing scores are unknown.

Run `python -m scripts.rescore_july` from the clone root with the private frozen inputs in place. It writes [july_rescore.csv](july_rescore.csv) plus the complete local trace at `artifacts/phase0/audit/eligibility.csv`. The original repository is unchanged.
