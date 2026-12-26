# Seven-feature long-history baseline

This is the required Step 2 result, recorded before creating or using any event
calendar. The complete machine-readable result is `reports/baseline_7feature.json`.

## Protocol

- Inputs: the unchanged seven features from [v1 spec](phase0/v1_spec.md) Section 3
- Model: one LightGBM multiclass model per product with the existing parameters
- Data: 19,118 Coflnet observations from 2026-06-12 through the live-source
  cutover on 2026-09-09
- Cadence: fixed two-hour aggregate bars; five ticks therefore means ten hours
- Evaluation: expanding walk-forward training, 7-day validation/test windows,
  five-tick purges, and 4-5 complete test windows per product
- Gap handling: feature history, labels, and simulated trades restart after any
  gap above three hours
- Ranking gate: at least 30 ML-gated trade attempts across test windows
- Uncertainty: deterministic 2,000-sample 95% bootstrap intervals on mean
  capital-normalized return per attempted trade
- Costs: the configured 1.25% sell tax is applied to every completed sell leg

## Classification result

Across 5,601 held-out predictions, LightGBM produced:

- Macro-F1: **0.4368**
- Accuracy: **0.5412**
- Log loss: **0.9942**

The fold-local training-majority classifier produced macro-F1 **0.2303** and
accuracy **0.5278**. LightGBM improves class balance substantially but improves
accuracy by only 1.34 percentage points.

The old macro-F1 of 0.251 and this 0.4368 result are not an isolated row-count
comparison: the public Coflnet source changes the observation/label horizon from
approximately 20-second ticks to two-hour aggregate bars. It is evidence that
the model can classify this slower target better, not proof that more data fixed
the original short-horizon model.

## Trading result

All 20 products passed the predeclared 30-trade gate. Net of sell tax, ML-gated
market making beat plain market making on **6/20**, tied on **3/20**, and lost on
**11/20** products. It beat momentum on **14/20** products. No product's 95%
bootstrap interval for the ML-minus-plain mean return excluded zero in either
direction.

Across products, unweighted one-unit coin profit was 210,406 for ML-gated,
216,900 for plain market making, and 4,848 for momentum. ML trailed plain market
making by 6,494 coins (2.99%). These cross-product coin totals are not a robust
portfolio metric because one unit has very different capital value by product.
They are included for completeness, not used as the headline comparison.

`KISMET_FEATHER` alone contributed a 143,238-coin ML advantage, while its Step 1
overlap check had a 2.53% median Coflnet/live price disagreement. Excluding that
data-quality-sensitive item, ML trailed plain market making by 149,732 coins.
This sensitivity is another reason not to claim a win.

| Rank | Product | Folds | ML trades | ML PnL | Plain MM PnL | ML - Plain | Momentum PnL |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | ENCHANTED_WHEAT | 4 | 83 | 454 | 465 | -11 | 296 |
| 2 | ENCHANTED_IRON_BLOCK | 4 | 86 | 41,606 | 44,389 | -2,783 | 27,271 |
| 3 | BOX_OF_SEEDS | 4 | 95 | 32,292 | 30,992 | 1,300 | 17,407 |
| 4 | ENCHANTED_GOLD_BLOCK | 4 | 75 | 25,517 | 26,511 | -994 | 19,910 |
| 5 | CROPIE | 4 | 97 | 9,178 | 11,544 | -2,366 | 4,638 |
| 6 | MUTANT_NETHER_STALK | 4 | 66 | 17,350 | 21,939 | -4,589 | 10,227 |
| 7 | SHARD_HIDEONLEAF | 4 | 96 | 102,411 | 107,079 | -4,668 | 78,160 |
| 8 | KISMET_FEATHER | 4 | 96 | 420,452 | 277,214 | 143,238 | 150,682 |
| 9 | ENCHANTED_SNOW_BLOCK | 4 | 62 | 142 | 135 | 7 | 97 |
| 10 | COMPOST | 4 | 131 | 5,635 | 5,635 | 0 | 2,542 |
| 11 | GRIFFIN_FEATHER | 4 | 84 | 32,675 | 32,675 | 0 | 32,009 |
| 12 | TARANTULA_SILK | 4 | 83 | 23,082 | 23,082 | 0 | 18,248 |
| 13 | SUMMONING_EYE | 4 | 86 | 285,929 | 335,828 | -49,899 | 247,902 |
| 14 | CRYSTAL_FRAGMENT | 4 | 116 | 33,195 | 74,549 | -41,354 | 73,036 |
| 15 | ENCHANTED_CLAY_BLOCK | 5 | 132 | 1,697 | 1,125 | 572 | 1,065 |
| 16 | ENCHANTED_MELON_BLOCK | 4 | 111 | -125 | -125 | 0 | 54 |
| 17 | ENCHANTED_SULPHUR_CUBE | 4 | 82 | -558 | -2,170 | 1,613 | 1,770 |
| 18 | BOOSTER_COOKIE | 4 | 65 | -787,839 | -741,663 | -46,177 | -664,452 |
| 19 | ENCHANTED_SLIME_BLOCK | 4 | 84 | -5,283 | -5,869 | 586 | -5,111 |
| 20 | ENCHANTED_DIAMOND_BLOCK | 4 | 75 | -27,403 | -26,434 | -969 | -10,903 |

## Conclusion before event features

The slower, longer dataset improves predictive macro-F1, but ML gating still
does not add dependable economic value over plain market making. The primary
item-level result is 6 wins out of 20 with zero statistically resolved return
advantages. Step 3 must use these exact folds, gates, costs, and baselines.
