# Skyblock ML Trading Platform

A local research pipeline for screening Hypixel SkyBlock Bazaar items, collecting
ticks, engineering time-safe features, training one model per item, simulating
market-making strategies, and reviewing held-out results in a read-only dashboard.

This is a research and backtesting system. It does not place live orders.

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
A fresh evaluation will be published only after a continuous multi-week sample
has been collected and the strengthened walk-forward methodology is complete.

## Architecture

```text
Hypixel Bazaar API
        |
        v
Rust ingestor --> Redis stream:bazaar --> Python feature consumer --> TimescaleDB
                                                   |                 |         |
                                                   |             raw ticks  features
                                                   |                 |
                                                   +-----------------+
                                                                     |
                                                                     v
                                                               tick export
                                                                     |
                         +-------------------------------------------+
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

Each item is split chronologically into 60% train, 20% validation, and 20% test.
A five-tick purge separates the partitions. Flat-band thresholds are fitted only
on training returns, and ranking uses held-out backtest performance rather than
model confidence.

## Prerequisites

- Python 3.12
- Rust stable toolchain
- Docker Desktop (for the included Redis and TimescaleDB services)
- `libomp` on macOS for LightGBM (`brew install libomp`)

Create the Python environment:

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
```

Start the local services and create the Layer 3 table. If Redis is already
running on port 6379, start only TimescaleDB with
`docker compose up -d timescaledb`:

```bash
docker compose up -d
export POSTGRES_DSN='postgresql://skyblock:skyblock@127.0.0.1:5433/skyblock'
docker compose exec -T timescaledb \
  psql -U skyblock -d skyblock < db/migrations/001_bazaar_features.sql
docker compose exec -T timescaledb \
  psql -U skyblock -d skyblock < db/migrations/002_bazaar_ticks.sql
```

The defaults are documented in `.env.example`. Redis is available at
`redis://127.0.0.1:6379`; this project's TimescaleDB is on port 5433 to avoid
colliding with a conventional PostgreSQL instance on 5432.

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

Start Redis, then run the ingestor from the repository root:

```bash
cargo run --release --manifest-path ingest/Cargo.toml
```

It polls the Bazaar API every 20 seconds and appends Layer 2 messages to
`stream:bazaar`. The feature consumer archives selected raw ticks in the
`bazaar_ticks` hypertable before acknowledging their eventual feature rows, so
history survives Redis stream trimming. Export the durable history when enough
ticks are available:

```bash
.venv/bin/python scripts/export_timescale_ticks.py \
  --postgres-dsn "$POSTGRES_DSN"
```

`scripts/export_ticks.py` remains available only as a short-window Redis
recovery/export tool.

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

Then keep it current from Redis Streams:

```bash
POSTGRES_DSN="$POSTGRES_DSN" .venv/bin/python -m features.consumer
```

The consumer buffers by item until the five future ticks required by the label
exist. Accepted raw ticks are written immediately; Redis entries are
acknowledged only after their dependent feature rows are also durable. Raw and
feature writes for each batch share one database transaction. After a restart
the consumer claims pending messages and reloads the prior 20 acknowledged
ticks from the stream before resuming rolling features.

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

```bash
.venv/bin/uvicorn dashboard.app:app --host 127.0.0.1 --port 8000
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
artifacts, leaderboard assembly, and dashboard endpoints. Rust ingestion tests
are still being added; until then, `cargo test` compiling with zero cases is not
treated as test coverage.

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
