# SkyBlock Bazaar Flip Lab • Active research protocol

Updated December 25, 2026. This supersedes the [historical v1 specification](reports/phase0/v1_spec.md). The current work covers collection and offline execution comparisons only. Model fitting, order placement and the manual pilot are outside this phase.

## Collection and coverage

One local worker requests the keyless [Bazaar feed](https://api.hypixel.net/#tag/SkyBlock/paths/~1v2~1skyblock~1bazaar/get) every **60 seconds** for all items. The interval is an operating choice under [Hypixel’s API policy](https://developer.hypixel.net/policies/). Cache the entire response, including quick status and the visible levels. The feed does not expose the entire exchange queue, the identity of traders, or a trade tape. Use local receipt time for availability, source time for age, and one archive per distinct increasing source timestamp for analysis.

Allow up to 90 seconds between adjacent source times and between adjacent receipts. A longer gap prevents attributing depth changes to executions across that interval. Exclude quotes older than 120 seconds on receipt. Keep missing slots, stale time and interrupted attempts in coverage reporting. Respect Retry-After, back off after errors and retain the last deadline across restarts. See [operations](deploy/README.md).

## Findings that motivate the comparison

The [July reproduction](reports/v1_replay_audit.md) retained 20 items. Plain had 12,655 item timestamps, while ML could act at 6,380. The future label-gap check removed 6,075 and two end-of-series filters removed another 200. Matching the entry sets reduced the simulated profit gap from 14.42 million to 1.92 million coins, or 86.7%. ML went from 1 win and 19 losses to 0 wins, 11 ties and 9 losses. Since the timestamp filter uses future information, matching is a diagnostic only. The new schedule is independent of predictions and future observations.

| July plain flipping | All attempts | Closed | Losses | Losses per closed trade | Missed buys | Missed sales |
|---|---:|---:|---:|---:|---:|---:|
| Original | 3,660 | 2,388 | 68 | 2.85% | 740 | 532 |
| Equal eligibility | 2,062 | 1,487 | 23 | 1.55% | 298 | 277 |

All 23 matched losses were on ENCHANTED_DIAMOND_BLOCK. Its 319 ML outputs were flat. A filter on the fixed list could recover at most 14,274.74 coins by skipping every loser and keeping every winner, about 0.056% of plain net coins. This hindsight calculation excludes rescheduling. A skipped trade can free a later entry in the real runner. Failed sales were scored at zero, so the recorded loss rate understates unresolved exposure. Reproduce with `python -m scripts.plain_loss_check`. See [per-item counts](reports/phase0/plain_losses.csv) and [prediction audit](reports/phase0/july_findings.md).

## Fixed 48-hour comparison

Run `deploy/watch-local.sh` from the project root to start the collector and both reports on the same local archive. The previous interrupted 54-poll run is preserved separately. The first logged poll sets the anchor. Require 48 elapsed hours and at least 2,736 of the 2,880 minute slots with fresh, distinct, verified archives. If insufficient, move forward one hour at a time until the earliest qualifying window. Do not select windows by simulated profit. The coverage report separately preserves the first 48 hours, even if that period fails.

- Use the 20 historical [products](data/products.json), with hourly decisions at offsets 0 through 46 and a fixed five-minute entry delay. This creates 940 independent one-unit opportunities. Reserve the remaining time for exits. No strategy chooses its own next start.
- Use the first fresh, valid two-sided book within 90 seconds of each planned entry. All four scenarios must start on that exact receipt. Require actual quick status for v1. No replacement with top-of-book prices. If the closing observation or a scenario is missing, mark the whole opportunity unresolved, retain its reason, and omit it equally from all four scored samples. Report planned, paired, missing and gapped windows and a separate gap-free sensitivity check.
- Charge 125 basis points on sales. For the three book scenarios join the best bid and ask without a price improvement. The deadline is 60 minutes after planned entry. At the first valid book within three minutes after the deadline, attempt to close against visible bids only. Keep unliquidated units. The Rust engine uses thousandths of a coin and rounds fees per fill. V1 retains its original floating-point arithmetic.

### Four reported scenarios

1. **V1.** Call the original [simulate_trade](backtest/engine.py) independently for each shared entry. Post at quick-status sellPrice. The first of the next five valid observations with sellPrice at or below the posted price buys one unit at that price. Set the ask at the buy row's quick-status buyPrice. The first of the following five rows with buyPrice at or above the ask sells at that ask. The two windows are independent and use ticks. Equality suffices. Missed purchases and timed-out sales book zero. Also report outstanding inventory and actual simulated cash debits separately. The frozen-book test earns 3.6875 coins at 100/105 without evidence of any trade.
2. **Naive.** Fill the buy immediately and the resting exit at its limit on the next eligible observation. Ignore queue and depth for these fills.
3. **Queue.** Track visible size ahead at placement. When a known price level shrinks, assume 50% of the decline was executed, round down to whole units, consume the queue ahead first, then allocate any remainder. Also permit visible opposing quotes crossing the limit, without counting depletion twice. This fraction is an uncalibrated assumption.
4. **Quote crossing.** Require a later opposing ask at or below the bid to buy, or an opposing bid at or above the ask to sell. Limit quantity to visible size. No inference from same-side depletion.

Optimistic depletion remains an optional fifth UI scenario. It is excluded from the four-way report.

## Reporting

Write `comparison.md`, `comparison.json` and `entries.json` under  `artifacts/phase0/local-run/comparison/`. Report booked profit, net cash, buy fill rate, completed round trips before forced sales, forced sales and residual units. Both rates use all paired opportunities. Include forced exits in booked profit and show the net cash debit of remaining inventory. V1 preserves its historical zero for timed-out sales in the booked column. The differences reflect prices, horizons and accounting as well as fill rules. They are sensitivity estimates, neither measured overstatement of actual profit nor returns on a funded portfolio.

A dated in-game screenshot with the same item, instant-buy and instant-sell quotes, quantity and time is still required for a direct side check. This protocol requires no real order.
