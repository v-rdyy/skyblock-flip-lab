# Skyblock ML Trading Platform

A local research pipeline for screening Hypixel SkyBlock Bazaar items, collecting
ticks, engineering time-safe features, training one model per item, simulating
market-making strategies, and reviewing held-out results in a read-only dashboard.

This is a research and backtesting system. It does not place live orders.

## Flip Lab v2

The experimental v2 path records visible book levels, replays one paper flip
through four fill scenarios, and tracks prospective fill predictions. It runs
locally without Redis, TimescaleDB, or Docker. See [the v2 quickstart](flip_lab/README.md)
and [the reproduced v1 audit](reports/v1_replay_audit.md).

## Project status

All eight stages in `SPEC.md` have implementation scaffolding:

1. Tradability screening
2. Backtest and fill simulation
3. Rust ingestion to Redis Streams
4. Feature engineering and five-tick labels
5. Redis consumer and TimescaleDB feature storage
6. Per-item LightGBM training with MLflow tracking
7. Held-out strategy leaderboard
8. Read-only results dashboard

Generated data and model artifacts are deliberately not checked in. The prior
July/August artifacts are stale and are not valid evidence of model performance.
The checked-in reports use the strengthened walk-forward methodology on the
validated Coflnet backfill. Native 20-second evaluation remains pending while a
continuous live sample accumulates.

## Data provenance

The versioned source boundary is recorded in `data/data_sources.json`. Evaluation
history before `2026-09-09T23:00:21.002Z` is sourced from the
[SkyCofl/Coflnet Bazaar history API](https://sky.coflnet.com/wiki/api); ticks at
or after that cutover are collected directly from Hypixel by this repository's
Rust ingestor. Source provenance is stored with each TimescaleDB tick.

The current candidate start for a gap-clean native live window is
`2026-09-20T22:37:01.025Z`, recorded separately from the source cutover in
`data/data_sources.json`. Earlier live ticks remain durable, but the continuity
gate found collection outages and excludes them from a future continuous-window
claim. The candidate was reset after replacing sequential per-product Redis
publishes with one pipelined batch per API snapshot. If the host, Docker, or the
upstream API stops long enough to breach the gate, this candidate must be reset
to the first complete snapshot after the latest outage.

Coflnet's public history response is not equivalent to a native raw Hypixel
snapshot: for the requested historical range it is aggregated to two-hour
intervals, omits order counts, and returns timestamps without an explicit UTC
suffix. Imported rows therefore set both order counts to zero and mark
`order_counts_observed = false`; those fields are not model inputs. Evaluation
uses one fixed two-hour cadence on both sides of the cutover rather than mixing
two-hour history with 20-second live ticks. The detailed Coflnet export requires
an authenticated Premium account and is not used.

## Architecture

```text
Hypixel Bazaar API
        |
        v
Rust ingestor --> Redis stream:bazaar --> raw-tick archiver --> TimescaleDB raw ticks
                         |
                         +----------------> feature consumer --> TimescaleDB features
                                                                  |
                         TimescaleDB raw ticks --> tick export -----+
                                                                  v
                                                   per-item LightGBM + MLflow
                                      |
                                      v
                       held-out strategy backtests
                                      |
                                      v
                           leaderboard artifacts
                                      |
                                      v
                           read-only dashboard
```

The production trainer uses a chronological 60% train, 20% validation, and 20%
test split. The published long-history experiments use expanding walk-forward
training with fixed seven-day validation and test windows at the two-hour source
cadence. Both paths purge the five-tick label horizon. Flat-band thresholds are
fitted only on training returns, and ranking uses held-out backtest performance
rather than model confidence.

## Current research result

The fixed-cadence backfill contains 19,118 accepted rows from June 12 through
September 9, 2026. Three malformed source rows were rejected, 739 product-level
gaps exceeded three hours, and the longest common outage was 146 hours. The
public Coflnet history is a two-hour aggregate, not native 20-second tick data,
so this experiment changes both sample length and the real-time meaning of the
five-tick target. It cannot isolate data volume alone. See
[`reports/backfill_data_quality.md`](reports/backfill_data_quality.md).

The unchanged seven-feature baseline produced 5,601 held-out predictions across
20 products: macro-F1 0.4368 and accuracy 0.5412, versus 0.2303 and 0.5278 for a
train-fold majority classifier. ML-gated market making beat plain market making
on 6/20 products and momentum on 14/20 after the minimum 30-trade filter. No
product had a positive 95% bootstrap interval for ML minus plain market-making
mean return. Aggregate one-unit P&L was 210,406.14 for ML gating and 216,900.05
for plain market making. See
[`reports/baseline_7feature.md`](reports/baseline_7feature.md).

Adding the source-cited event calendar reduced macro-F1 to 0.4176 and accuracy to
0.5356. It still beat plain market making on 6/20 products, with zero statistically
positive item-level advantages. Its aggregate P&L exceeded plain market making by
25,931.73, but Kismet Feather alone contributed 143,237.89 of advantage; excluding
that single largest contribution, the event model trailed plain market making by
117,306.15. The honest conclusion is that neither model currently demonstrates
dependable value over plain market making. See
[`reports/event_features.md`](reports/event_features.md).

## Prerequisites

- Python 3.12
- Rust stable toolchain
- Docker Desktop (for the supervised collection stack)
- `libomp` on macOS for LightGBM (`brew install libomp`)

Create the Python environment:

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
```

Build and start the supervised core collection stack:

```bash
docker compose build ingestor raw-archiver
docker compose up -d
export POSTGRES_DSN='postgresql://skyblock:skyblock@127.0.0.1:5433/skyblock'
```

This starts Redis, TimescaleDB, idempotent migrations, the Rust ingestor, and a
threshold-independent raw-tick archiver. Each long-running service has an
expiring heartbeat, a dependency-aware health check, and
`restart: unless-stopped`. Migrations run before database consumers start.

The defaults are documented in `.env.example`. Redis is exposed at
`redis://127.0.0.1:6380` to avoid colliding with a conventional local Redis;
this project's TimescaleDB is on port 5433 to avoid PostgreSQL on 5432. Docker
Desktop and the host must remain running and awake for a genuinely continuous
sample.

Check service health with:

```bash
docker compose ps --all
```

Before regenerating any thresholds or model artifacts, run the collection gate
with the timestamp at which the uninterrupted collection window began:

```bash
.venv/bin/python scripts/check_collection.py \
  --postgres-dsn "$POSTGRES_DSN" \
  --start-timestamp-ms <fresh-window-start>
```

The default gate requires at least 14 days, all 20 products, no gaps over 60
seconds, and a newest tick no more than 120 seconds old. A failed gate exits
nonzero; do not run the artifact pipeline around it.

## Run the pipeline

### 1. Screen items

Inspect the saved snapshot with the locked literal thresholds:

```bash
.venv/bin/python screen/screener.py \
  --data screen/snapshot.json \
  --min-volume 100000 \
  --max-spread-pct 0.05 \
  --min-side-orders 30 \
  --top 20
```

`data/products.json` is the committed 20-item working set used by later stages.

### 2. Collect ticks

The default Compose stack runs the ingestor continuously. For a manual local
run instead:

```bash
REDIS_URL=redis://127.0.0.1:6380 \
  cargo run --release --manifest-path ingest/Cargo.toml
```

It polls the Bazaar API every 20 seconds and appends Layer 2 messages to
`stream:bazaar` in one Redis pipeline per snapshot. The feature consumer
archives selected raw ticks in the `bazaar_ticks` hypertable before acknowledging
their eventual feature rows, so
history survives Redis stream trimming. Export the durable history when enough
ticks are available:

```bash
.venv/bin/python scripts/export_timescale_ticks.py \
  --postgres-dsn "$POSTGRES_DSN"
```

`scripts/export_ticks.py` remains available only as a short-window Redis
recovery/export tool.

Backfill the versioned historical range and write a data-quality report with:

```bash
.venv/bin/python -m scripts.backfill_coflnet \
  --postgres-dsn "$POSTGRES_DSN"
```

Responses are cached under ignored `data/coflnet-cache/`. The importer validates
timestamps, price orientation, duplicates, expected-cadence gaps, and nearest
live observations in the overlap window before its output is eligible for model
evaluation. The generated report is written to
`artifacts/backfill/coflnet_quality.json`.

Export the source-policy-compliant fixed-cadence dataset with:

```bash
.venv/bin/python -m scripts.export_evaluation_ticks \
  --postgres-dsn "$POSTGRES_DSN"
```

By default this ends at the source cutover, producing the historical-only input
for the isolated baseline. A later end timestamp includes only full two-hour
live bins after the cutover; stale local rows before the cutover are excluded.

Run the locked seven-feature walk-forward baseline with:

```bash
.venv/bin/python -m modeling.evaluate
```

The versioned event calendar is `data/events.json`. Each entry records the exact
official announcement timestamp, affected product IDs, rationale, and source URL.
Event features are unavailable before `published_at`, even if an event is later
known to have been effective. Run the controlled event-feature comparison with:

```bash
.venv/bin/python -m modeling.evaluate_events
```

The event runner reads the baseline protocol and fails if products, folds,
thresholds, model settings, tax, plain market making, or momentum outputs change.

### 3. Fit label thresholds

Fit one flat-band threshold per item from the training partition only:

```bash
.venv/bin/python scripts/compute_thresholds.py
```

The result is `data/thresholds.json`. There is intentionally no arbitrary
fallback threshold.

### 4. Populate and maintain TimescaleDB

Backfill both the raw-tick archive and feature table from existing CSV history:

```bash
.venv/bin/python -m features.backfill --postgres-dsn "$POSTGRES_DSN"
```

Then enable the supervised feature consumer:

```bash
docker compose --profile features up -d feature-consumer
```

The consumer buffers by item until the five future ticks required by the label
exist. Accepted raw ticks are written immediately; Redis entries are
acknowledged only after their dependent feature rows are also durable. Raw and
feature writes for each batch share one database transaction. After a restart
the consumer claims pending messages and reloads the prior 20 acknowledged
ticks from the stream before resuming rolling features.

Do not enable this profile with old thresholds. Raw collection does not depend
on this service and continues through the independent `raw-archiver` while a
fresh sample accumulates.

Useful consumer settings are `REDIS_URL`, `BAZAAR_STREAM`,
`FEATURE_CONSUMER_GROUP`, `FEATURE_CONSUMER_NAME`, `FEATURE_TABLE`,
`RAW_TICK_TABLE`, `FEATURE_THRESHOLDS_PATH`, and `MAX_GAP_SECONDS`.

### 5. Train models

Train from exported CSVs and log runs to the local SQLite MLflow store:

```bash
.venv/bin/python -m modeling.train --source csv
```

To train from TimescaleDB instead:

```bash
.venv/bin/python -m modeling.train \
  --source timescale \
  --postgres-dsn "$POSTGRES_DSN"
```

Models, metadata, held-out predictions, and the training summary are written to
`artifacts/models/`. MLflow uses `sqlite:///mlflow.db` unless
`MLFLOW_TRACKING_URI` is set.

### 6. Build the leaderboard

```bash
.venv/bin/python -m leaderboard.assemble
```

This evaluates the three locked strategies on held-out ticks only:

- Pure market making
- Momentum following
- ML-gated market making

Results are written to `artifacts/leaderboard/`. The leaderboard is ordered by
ML-gated Sharpe-like score, then net profit, then lower drawdown.

### 7. Open the dashboard

After fresh, validated leaderboard artifacts exist, start the supervised
dashboard profile:

```bash
docker compose --profile results up -d dashboard
```

Open `http://127.0.0.1:8000`. The dashboard reads generated artifacts only; it
does not write data or expose strategy-building controls.

## Testing

```bash
.venv/bin/pytest -q
cargo test --manifest-path ingest/Cargo.toml
```

The Python tests cover screening, fill semantics, metrics, feature and label
timing, Redis buffering/recovery, Timescale writes, chronological splits, model
artifacts, walk-forward evaluation, causal event features, leaderboard assembly,
and dashboard endpoints. Rust tests cover tick conversion, invalid products,
unchanged or stale snapshots, JSON serialization, and the bounded Redis Streams
publish command.

## Backtest limitation

The fill model is deliberately optimistic, as required by `SPEC.md`: crossing
volume at an order's price is treated as sufficient for a fill, queue position
is ignored, partial fills are not modeled, and the same tick cannot fill both
entry and exit. Reported returns are research estimates, not executable profit
forecasts. The configurable sell tax defaults to 1.25%.

## Spec clarifications

Three contradictions or omissions are implemented explicitly rather than hidden:

- `SPEC.md` Section 3 writes spread as `sell_price - buy_price`, while Section 2
  establishes `sell_price < buy_price`. The implementation uses the positive
  spread `buy_price - sell_price`, consistent with the locked screening logic.
- Section 4 locks `min_volume = 100,000`, but its rationale says 100 million and
  its survivor count does not match the current saved snapshot under either
  threshold. The implementation keeps the literal locked value and takes the
  top 20 ranked survivors for the current working set.
- Section 3 defines Layer 3 columns but no table name. Migration 001 establishes
  `bazaar_features` as the project table, configurable through `FEATURE_TABLE`.
  Durable Layer 1 retention is an operational extension requested after the
  locked spec; migration 002 establishes `bazaar_ticks`, configurable through
  `RAW_TICK_TABLE`.
