# Bazaar Flip Lab

Flip Lab is the v2 research path. The original collector, model, and dashboard remain runnable from the root README. This path uses captured Bazaar quotes and simulated execution. It has no game client or mechanism for placing orders.

## Start locally

From the repository root, with the Python dependencies installed in the existing environment or in a new virtual environment:

```sh
cargo build --locked --manifest-path ingest/Cargo.toml --bin flip-capture --bin flip-replay
python -m flip_lab replay
python -m flip_lab serve --port 8018
```

Open [the local replay](http://127.0.0.1:8018/). The default input is the synthetic example defined in the project spec. It produces 4,675 coins with assumed full fills and 1,890 coins under the queue scenario. These are fixture results. The app listens on loopback, reads archived data, and does not issue network requests from the browser.

If the binaries are built into a separate target directory, set `FLIP_REPLAY_BIN` to the absolute path of the replay executable before starting Python. Install the root `requirements-dev.txt` to run the Python tests. `test_replay.py` uses the built Rust CLI to check both language layers together.

## Phase 0 capture and coverage

Use one collector. The following command starts or resumes the local archive, coverage reporter and comparison worker together. It checks for existing workers before starting them. The session must remain open, and the Mac must remain awake. Keep it plugged in with its lid open. For Linux, see the [deployment guide](../deploy/README.md). The [July audit](../reports/v1_replay_audit.md) describes the earlier dataset.

```sh
deploy/watch-local.sh
```

The current local run lives in `artifacts/phase0/local-run`. The first attempt, under `artifacts/flip-lab/live`, stopped after 54 polls. It is excluded from the fresh window. In a second terminal, open the UI on the current archive or run an independent file check.

```sh
FLIP_ARCHIVE=artifacts/phase0/local-run/live python -m flip_lab serve --port 8018
python -m scripts.coverage_48h artifacts/phase0/local-run/live artifacts/phase0/local-check --verify
```

The collector makes a single public request per minute, holds off after throttling, and persists compressed responses and per-poll logs. The replay accepts existing JSON and new gzip files. Its real-data gap limit is 90 seconds on either clock. A one-minute, zero-delay run only tests plumbing. After at least 65 minutes plus close grace, use a decision timestamp from a covered period and the default five-minute entry delay and 60-minute horizon. Check gaps, stale quotes and incomplete windows before interpreting any output.

```sh
python -m flip_lab replay --archive artifacts/phase0/local-run/live --product ENCHANTED_IRON_BLOCK \
  --decision-at-ms "$DECISION_MS"
```

Replay decodes `sell_summary` as bids and `buy_summary` as asks, consolidates equal price levels, and uses receipt times to avoid replaying updates before they were available. It skips invalid or crossed books and suppresses flow assumptions across a data gap. The CLI reads all selected capture files. The UI previews the most recent 120 files.

Book-based cash accounting uses thousandths of a coin as integer units. Sales fees round to the nearest thousandth per fill in the paper simulator. The fee is a configurable assumption. Quote crossing uses the visible counterparty depth under the designated scenario, while optimistic and queue scenarios can attribute a configurable fraction of observed depth declines to trades. A quote snapshot cannot prove that our hypothetical resting order would have received any fill. Scenario results are sensitivity estimates, and their profits are not guaranteed bounds.

The horizon starts at the first eligible clock time even if delayed data shortens the time left to enter. The first fresh book at or after the deadline is used for a visible-depth-only close if it falls within the close grace period. Any residual inventory stays open. Its lowest-visible-bid reference value, zero-value stress cash result, and closed-trade P&L are shown separately.

The Python replay adds v1 as a separate scenario using the original simulator and the archived quick-status prices. The golden fixture supplies synthetic quick-status values. The UI scales v1 as identical one-unit copies when quantity exceeds one. The matched study always uses one unit. See [the comparison protocol](../SPEC.md).

## Prediction ledger and later manual trials

The SQLite log records a future prediction before a manual placement can be entered. Locally recorded rows are hash-chained, receipt times are separately retained, and SQLite blocks updates and deletes through the application. This is local evidence, not an independently timestamped or publicly published forecast. A database administrator controls the file and the clock. The app does not claim otherwise.

The CLI supports these commands:

| Command | Purpose |
| --- | --- |
| `forecast` | Save a probability, position size, side, eligible time, model and optional exact book reference. The default is a constant-probability shadow forecast. Use `--manual-trial` only for a real planned order. |
| `observe` | Record a real order's placement, cumulative observed fills, or cancellation. The actual price and size at placement must match the forecast. |
| `fit-fills` | Fit a small logistic regression using fully resolved manual trials with precommitted features and observations recorded before the specified cutoff. The output includes a smoothed training-only fill-rate baseline. |
| `score-fills` | Score one frozen model on later real orders with Brier score and calibration buckets. The result shows observations excluded because the label is unknown. |
| `verify-ledger` | Verify the local sequence and hashes. |

Run any subcommand with `--help` for arguments. A live manual forecast can use a recent capture via `--snapshot`, with a planned order price in thousandths of a coin via `--limit-millis`. At placement, use that exact amount and size and record the actual observation timestamp. The label is full fill within 60 minutes of placement. An order observed fully filled for the first time after the deadline is ambiguous unless an earlier observation settles what happened at the deadline. Early cancellations are reported as unresolved rather than scored as failed fills.

The manual workflow starts with the small pilot from the spec. Longer autonomous collection, external timestamping/publication, a calibrated queue proxy, and profit ranking across a shared budget are subsequent milestones. The current replay handles one position at a time.
