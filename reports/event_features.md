# Event Feature Evaluation

## Result

Event features did not establish a stronger economic result.

| Metric | Seven-feature baseline | With event features | Difference |
| --- | ---: | ---: | ---: |
| Macro-F1 | 0.4368 | 0.4176 | -0.0192 |
| Accuracy | 0.5412 | 0.5356 | -0.0055 |
| Items beating plain market making | 6/20 | 6/20 | +0 |
| Aggregate ML-gated net P&L (one unit per entry) | 210,406.14 | 242,831.79 | +32,425.65 |

The event model beat the seven-feature model on 8/20 jointly eligible products and lost on 3/20; the remaining 9 tied.
Against plain market making, 0 items had a positive 95% bootstrap interval and 0 had a negative interval.
The aggregate event-model advantage over plain market making was +25,931.73, but KISMET_FEATHER alone contributed +143,237.89. Excluding that single largest absolute contribution, the event model trailed plain market making by -117,306.15.

## Controlled Comparison

The event run uses the exact Step 2 products, chronological folds, purge, five-tick labels, train-only flat thresholds, LightGBM settings, sell tax, minimum 30-trade filter, and bootstrap settings. The runner rejects the report unless fold boundaries, thresholds, plain market making, and momentum outputs are identical.

Event features are visible only when `published_at <= row timestamp`. An event that was effective but not yet public cannot affect the row.

## Per Product

| Product | Baseline F1 | Event F1 | F1 delta | Baseline ML P&L | Event ML P&L | Plain MM P&L |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| BOOSTER_COOKIE | 0.4425 | 0.4425 | +0.0000 | -787,839.20 | -787,839.20 | -741,662.59 |
| BOX_OF_SEEDS | 0.3987 | 0.3634 | -0.0353 | 32,291.72 | 32,292.92 | 30,991.54 |
| COMPOST | 0.2104 | 0.2682 | +0.0578 | 5,635.05 | 5,635.05 | 5,635.05 |
| CROPIE | 0.4421 | 0.3462 | -0.0959 | 9,177.66 | 9,639.15 | 11,543.50 |
| CRYSTAL_FRAGMENT | 0.4364 | 0.4200 | -0.0164 | 33,195.20 | 33,957.10 | 74,549.15 |
| ENCHANTED_CLAY_BLOCK | 0.3982 | 0.3982 | +0.0000 | 1,696.98 | 1,696.98 | 1,124.82 |
| ENCHANTED_DIAMOND_BLOCK | 0.4265 | 0.4265 | +0.0000 | -27,403.40 | -27,403.40 | -26,434.27 |
| ENCHANTED_GOLD_BLOCK | 0.4690 | 0.4690 | +0.0000 | 25,517.03 | 25,517.03 | 26,510.58 |
| ENCHANTED_IRON_BLOCK | 0.4410 | 0.3921 | -0.0490 | 41,606.33 | 41,606.33 | 44,389.17 |
| ENCHANTED_MELON_BLOCK | 0.3808 | 0.3909 | +0.0101 | -125.33 | -276.35 | -125.33 |
| ENCHANTED_SLIME_BLOCK | 0.5381 | 0.4382 | -0.0999 | -5,282.55 | -2,802.84 | -5,868.81 |
| ENCHANTED_SNOW_BLOCK | 0.4663 | 0.4663 | +0.0000 | 141.88 | 141.88 | 135.24 |
| ENCHANTED_SULPHUR_CUBE | 0.4946 | 0.5345 | +0.0399 | -557.73 | 992.84 | -2,170.32 |
| ENCHANTED_WHEAT | 0.5718 | 0.5305 | -0.0413 | 454.03 | 458.09 | 465.42 |
| GRIFFIN_FEATHER | 0.3128 | 0.3684 | +0.0557 | 32,675.20 | 32,675.40 | 32,675.40 |
| KISMET_FEATHER | 0.3422 | 0.3422 | +0.0000 | 420,452.01 | 420,452.01 | 277,214.13 |
| MUTANT_NETHER_STALK | 0.4963 | 0.4650 | -0.0313 | 17,349.67 | 14,416.05 | 21,939.11 |
| SHARD_HIDEONLEAF | 0.3239 | 0.3293 | +0.0054 | 102,410.88 | 98,050.77 | 107,078.89 |
| SUMMONING_EYE | 0.3770 | 0.3119 | -0.0651 | 285,928.97 | 320,540.25 | 335,827.65 |
| TARANTULA_SILK | 0.3238 | 0.2492 | -0.0746 | 23,081.73 | 23,081.73 | 23,081.73 |

## Versioned Sources

- [SkyBlock's 7th Anniversary + SkyBlock Resource Pack News!](https://hypixel.net/threads/skyblocks-7th-anniversary-skyblock-resource-pack-news.6108272/): SkyBlock Seventh Anniversary Boost (`2026-06-11T15:45:08Z`).
- [[June 19] SkyBlock Patch Notes](https://hypixel.net/threads/june-19-skyblock-patch-notes.6112344/): Grand Feast Perk Removal (`2026-06-19T21:47:27Z`).
- [SkyBlock - Year 500 Century Celebration](https://hypixel.net/threads/skyblock-year-500-century-celebration.6114883/): Year 500 Century Celebration (`2026-07-02T00:26:33Z`).
- [Hypixel SkyBlock 0.26.1 - New Player Improvements, Harvest Feast Changes, Healing Revamp, and more!](https://hypixel.net/threads/hypixel-skyblock-0-26-1-new-player-improvements-harvest-feast-changes-healing-revamp-and-more.6127383/): SkyBlock 0.26.1 Farming and Harvest Feast Changes (`2026-07-22T15:12:35Z`).
- [Hypixel SkyBlock 0.27 - Torrhus Canyon & Critter Safari](https://hypixel.net/threads/hypixel-skyblock-0-27-torrhus-canyon-critter-safari.6132090/): SkyBlock 0.27 Torrhus Canyon and Critter Safari (`2026-08-04T15:14:01Z`).
- [[August 20] SkyBlock Patch Notes](https://hypixel.net/threads/august-20-skyblock-patch-notes.6141710/): Greenhouse Crop and Mutation Balance Patch (`2026-08-20T13:42:25Z`).

## Limitations

The experiment still uses Coflnet two-hour aggregates rather than native 20-second ticks. The calendar is deliberately small and source-constrained, and product impact mappings are plausible hypotheses rather than proof of causal exposure.
