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

## Capture and replay observed quotes

```sh
ingest/target/debug/flip-capture artifacts/flip-lab/live 4 60
python -m flip_lab replay --archive artifacts/flip-lab/live --product ENCHANTED_IRON_BLOCK \
  --entry-delay-ms 0 --horizon-ms 60000
```

The capture command makes a finite number of requests, waits at least 60 seconds between responses, and ends the run if it is throttled. It archives the response body with the local receipt time and writes it atomically as one file per distinct source timestamp. The archived API response includes the visible order summaries, not trade prints. Follow the [Hypixel API policy](https://developer.hypixel.net/policies/) when operating the collector.

Replay decodes `sell_summary` as bids and `buy_summary` as asks, consolidates equal price levels, and uses receipt times to avoid replaying updates before they were available. It skips invalid or crossed books and suppresses flow assumptions across a data gap. The CLI reads all selected capture files. The UI previews the most recent 120 files.

All cash accounting uses thousandths of a coin as integer units. Sales fees round to the nearest thousandth per fill in the paper simulator. The fee is a configurable assumption. Quote crossing uses the visible counterparty depth under the designated scenario, while optimistic and queue scenarios can attribute a configurable fraction of observed depth declines to trades. A quote snapshot cannot prove that our hypothetical resting order would have received any fill. Scenario results are sensitivity estimates, and their profits are not guaranteed bounds.

The horizon starts at the first eligible clock time even if delayed data shortens the time left to enter. The first fresh book at or after the deadline is used for a visible-depth-only close if it falls within the close grace period. Any residual inventory stays open. Its lowest-visible-bid reference value, zero-value stress cash result, and closed-trade P&L are shown separately.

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
