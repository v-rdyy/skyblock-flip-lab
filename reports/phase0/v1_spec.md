# Skyblock ML Trading Platform — Locked Spec

Status: design locked. Implementation (Claude Code) comes next.

## 1. Architecture & Build Order

1. Data contract (this doc)
2. Tradability screening (standalone Python script, no Rust/Redis needed)
3. Backtest framework (standalone, runs against static historical CSVs first)
4. Rust ingestion → Redis Streams (can build in parallel with 2/3)
5. Feature engineering (Python, consumes Redis Streams → writes TimescaleDB)
6. Per-item LightGBM models + MLflow tracking
7. Leaderboard assembly (ranks items by backtested performance, not model confidence)
8. Dashboard (read-only, see Section 6)

Rationale: the backtest harness is the project's actual differentiator, so it must
exist and be trusted before any model is built against it.

## 2. Bazaar Mechanics (ground truth, do not deviate)

- Insta-buy fills the cheapest *sell offer* in the book. Hypixel quotes ~4% above
  the cheapest offer as a buffer against fast-changing books.
- Insta-sell fills the highest *buy order* in the book.
- `buy_price` (API field) = price to insta-buy = top of sell-offer book.
- `sell_price` (API field) = price to insta-sell = top of buy-order book.
- Naive insta-flip (insta-buy then insta-sell same item) reliably loses money —
  spread + tax eat the margin. This is NOT the strategy we model.
- Real strategy: **market-making via placed orders** — place a buy order near
  `buy_price`, wait for fill, then place a sell order near `sell_price`, wait for
  fill. Profit = spread captured minus sell tax.
- Tax mechanics (verified, do not confuse these):
  - The insta-buy "4% above cheapest offer" is NOT a tax — it's a price buffer/
    quote so the purchase doesn't get derailed by a small mid-transaction price
    change. If the actual fill comes in below the buffer, the difference is
    refunded. Irrelevant to this project anyway since the strategy never
    insta-buys.
  - The real Bazaar tax is sell-side only: 1.25% base, reducible to 1% with the
    "Bazaar Flipper" Community Center perk. Applies identically whether exiting
    via insta-sell or via a filled sell order — there is no separate/higher
    tax rate for sell orders specifically.
  - Buy orders (and the buy side generally) are never taxed.
  - Tax rate is NOT a fixed constant — it can spike under certain Mayor
    perks (e.g. Mayor Aura raises it to 2.25%). Implement `sell_tax_pct` as a
    configurable parameter, default 1.25%, not a hardcoded value.
  - Applies ONLY on the sell leg of a simulated trade.
- Tick granularity is effectively ~20s (API poll-limited server-side update
  interval). Don't poll faster — duplicate data, no value. All window-based
  features (momentum, volatility) are defined in tick counts, not wall-clock
  time, because of this.

## 3. Data Contract

### Layer 1 — Raw tick (Rust ingestion, per item per poll)
```
product_id: string
buy_price: f64      // insta-buy price (top sell offer + ~4%)
sell_price: f64     // insta-sell price (top buy order)
buy_volume: u64
sell_volume: u64
buy_orders: u32
sell_orders: u32
timestamp: i64 (unix ms)
```

### Layer 2 — Redis Streams message
- Single shared stream (`stream:bazaar`), not per-item streams. One consumer
  group, filter by `product_id` downstream. Revisit only if item count scales
  into the thousands.
- Payload: Layer 1 tick, JSON or MessagePack.

### Layer 3 — Feature row (Python → TimescaleDB)
```
product_id, timestamp,
mid_price            // (buy_price + sell_price) / 2
spread                // buy_price - sell_price (positive bid-ask spread:
                       // cost to insta-buy minus proceeds from insta-sell)
spread_pct            // spread / mid_price
momentum_5t, momentum_20t     // % change in mid_price over N ticks, backward-only
volatility_20t                // rolling stddev of mid_price returns, backward-only
volume_imbalance               // (buy_volume - sell_volume) / (buy_volume + sell_volume)
label_direction_5t              // up / down / flat — ONLY forward-looking column
```

**Hard rule:** every column except `label_*` must be computable using only data
at or before `timestamp`. This needs an explicit test/assertion in the pipeline,
not just a convention — lookahead bugs silently inflate backtest performance and
are easy to introduce by accident (e.g. a centered rolling window).

### Label definition
- Target: **mid-price direction**, not raw spread-capture. Classify whether
  `mid_price` moves up / down / flat over the next 5 ticks (~100s), using a
  flat-band threshold (e.g. ±0.5% — exact threshold to be tuned empirically per
  item during modeling, not hardcoded blind).
- Why mid-price and not spread-capture directly: cleaner, more standard ML
  classification problem; spread-capture economics are modeled in the backtest
  layer instead, where order mechanics and tax actually live. Keeps the
  label/feature pipeline simple and the "is this profitable" complexity
  isolated to the harness.

## 4. Tradability Screening

- Standalone Python script, runs against historical or live Bazaar API data.
  No dependency on Rust/Redis/TimescaleDB — can be built and run first.
- Ranks all 100+ bazaar items down to a working set of top 10–20.
- Screening criteria (liquidity/spread based): leaning **mid-liquidity** items
  over highly illiquid ones — illiquid items have wider, noisier spreads and
  fewer ticks with real volume, which hurts both feature quality and the
  validity of the fill-simulation assumption in the backtest.
- Exact numeric thresholds (min volume, max spread_pct, etc.) to be determined
  empirically once real data is pulled — don't lock specific cutoffs blind.

### Locked thresholds (Stage 1 output, derived from live snapshot of 1,537 items)
- `max_spread_pct = 0.05` — bazaar spread_pct is heavily bifurcated (median
  39%, only 27% of items under 17%); 5% isolates the tier where round-trip
  cost can plausibly beat tax + execution risk.
- `min_volume = 100000` (weekly) — eliminates thin/dead items; 97% of all
  bazaar items fall below 100M/week, so this is a meaningful floor, not a
  trivial one.
- `min_side_orders = 30` (both buy and sell side) — **independent signal from
  volume, not redundant**: empirically `corr(weekly_volume, order_count) =
  0.030` across the filtered set. High weekly volume does NOT imply a deep
  order book; thin-book items make the optimistic top-of-queue fill assumption
  in Section 5 meaningfully worse, so this is filtered separately rather than
  inferred from volume.
- Result: 19 items survive all three filters (within the Section 4 target of
  10–20), excluding e.g. ENCHANTED_HUGE_MUSHROOM_1/2 which have high weekly
  volume but thin books (13–32 orders/side).
- Price tick granularity checked and is NOT an issue — bazaar prices are
  fractional, not integer-coin, so spread_pct is a genuine signal even for
  low-mid-price items (e.g. ENCHANTED_SNOW_BLOCK's 1.2% spread on a ~573-coin
  item is real, not a rounding artifact).

## 5. Backtest / Fill Simulation Logic

### Order fill model (deliberate simplification — state this in the README)
No real order-book depth/queue-position data is available from the API, so fills
are approximated by price crossing alone:

- A placed **buy order** is placed at `sell_price` (the bid) — this is where a
  buy order actually sits in the market. It fills at the first tick within the
  holding window where `sell_price <= order_price`.
- A placed **sell order** is placed at `buy_price` (the ask) — this is where a
  sell order actually sits. It fills at the first tick within the holding
  window where `buy_price >= order_price`.
- **Correctness note (caught during Stage 2 build, do not regress):** an
  earlier draft of this spec had buy orders placed at `buy_price` and sell
  orders at `sell_price` — i.e. buy at the ask, sell at the bid. Since
  `buy_price >= sell_price` always, that ordering structurally inverts the
  spread and makes positive gross profit impossible in any tick sequence,
  regardless of model quality. The corrected placement above (buy at bid,
  sell at ask) is the only version that allows the strategy to capture the
  spread at all — gross_profit = ask_at_sell_fill - bid_at_buy_fill, which can
  be positive.
- This is optimistic (assumes top-of-queue position) but never shows a
  physically-impossible fill, since it requires the price to actually cross the
  level. This tradeoff is acceptable and should be documented, not hidden.

### Order placement strategy (v1)
- **Aggressive / match-current-best**: place buy order at current `sell_price`
  (bid), sell order at current `buy_price` (ask) — i.e. tie for best queue
  position rather than trying to model a `tick_size` undercut (which varies
  per item and isn't well documented). Simpler and avoids a fragile per-item
  assumption.

### Trade simulation (one full round trip)
```
def simulate_trade(ticks, entry_idx, model_prediction, horizon_ticks, sell_tax_pct):
    if model_prediction == "down":
        return None  # don't trade against own signal

    buy_fill = simulate_buy_order(ticks, entry_idx, ticks[entry_idx].sell_price, horizon_ticks)
    if not buy_fill.filled:
        return Trade(filled=False)

    sell_fill = simulate_sell_order(ticks, buy_fill.fill_tick, ticks[buy_fill.fill_tick].buy_price, horizon_ticks)
    if not sell_fill.filled:
        return Trade(filled=False)  # bought but couldn't exit — must still count as a loss/timeout

    gross_profit = sell_fill.fill_price - buy_fill.fill_price
    net_profit = gross_profit - (sell_fill.fill_price * sell_tax_pct)
    return Trade(filled=True, net_profit=net_profit, ticks_held=sell_fill.fill_tick - buy_fill.fill_tick)
```

### Critical correctness rules
1. **Failed-exit trades count as losses/timeouts**, never silently dropped —
   dropping them would cause survivorship bias and inflate Sharpe-like ratio.
2. **Tax applies only on the sell leg.**
3. **No lookahead** anywhere in feature computation (see Section 3).
4. Backtest must use strict train/test time splits — no shuffling across time.

### Leaderboard metrics (per item, computed from simulated trades)
- Sharpe-like ratio (return distribution of trades, risk-adjusted)
- Max drawdown
- Hit rate (fraction of filled trades that were net-profitable)
- vs. buy-and-hold baseline
- Ranking is by backtested performance — NOT by raw model confidence/accuracy.

## 6. Dashboard (locked scope)

- **In scope:** read-only dashboard. Item selector (from the screened top
  10–20) → price chart with model predictions overlaid → backtest equity curve
  / drawdown chart for that item. 2–3 hardcoded strategies shown side-by-side
  for comparison (e.g. pure market-making baseline, momentum-following
  baseline, ML-gated strategy).
- **Out of scope (explicit future work, not built now):** open-ended
  user-authored strategy builder / DSL / sandboxed custom strategy execution.
  This is a separate, much larger project (strategy DSL, sandboxing, general
  backtest engine) and shifts the resume story from "ML systems + rigorous
  backtesting" toward "full-stack trading product," which overlaps with
  4mPointer's role in the portfolio. Noting it as future work is itself a
  legitimate resume line (shows deliberate scoping).

## 7. Open Items (intentionally deferred, not blocking implementation start)

- Exact flat-band threshold for `label_direction_5t` — tune empirically.
- Sell tax rate is verified (Section 2) but should be re-checked if Mayor
  perks/events are active during a given data-collection window, since it can
  spike (e.g. to 2.25% under Mayor Aura).

## 8. Implementation Process Rules (for Claude Code)

- Build in the order given in Section 1, one stage at a time. Do not start a
  stage until the previous one has been shown to and confirmed by the user.
- When implementation requires a decision that touches an open item (Section
  7), stop and surface the underlying data (e.g. a histogram, a distribution,
  a computed value) rather than silently picking a number.
- When something in this spec turns out to be wrong, underspecified, or
  contradicted by real data/API behavior once you're building against it,
  stop and flag it explicitly rather than quietly working around it or
  reinterpreting it.
- `sell_tax_pct` must be a configurable parameter (default 0.0125), never a
  hardcoded literal in trade logic.
- Don't build the strategy-builder / DSL (explicitly out of scope, Section 6).
  Don't add scope (auth, polish, extra strategies) ahead of finishing stages
  1–4 solidly.

## 9. Testing Requirements (for Claude Code)

- **No-lookahead test**: write an automated test that perturbs/masks future
  ticks relative to a given timestamp and confirms computed feature values
  (Section 3, Layer 3) for that timestamp are unchanged. This must be a real
  test, not a manual/visual check.
- **Tax correctness tests**: unit tests confirming (a) tax is applied only to
  the sell leg, (b) the buy leg is never taxed, (c) changing `sell_tax_pct`
  actually changes computed `net_profit`. See the formula in Section 5.
- **Survivorship bias test**: confirm failed-exit trades (bought but never
  filled the sell leg within the horizon) are still counted as losses/timeouts
  in the leaderboard metrics, not dropped from the trade set.
- **Fill-physicality test**: confirm the fill simulation never returns a fill
  at a tick where the relevant price did not actually cross the order price.