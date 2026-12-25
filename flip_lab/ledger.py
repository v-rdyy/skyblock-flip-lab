"""An append-only local research ledger. Its clock is controlled by this host."""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import time

ZERO_HASH = "0" * 64
FEATURES = ("is_buy", "spread_bps", "imbalance", "log_size_to_touch_depth", "aggressiveness_bps")
TRIAL_STATES = {"placed", "observed", "scheduled_cancel", "market_cancel"}


def canonical(data: dict) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


def checksum(previous: str, text: str) -> str:
    return hashlib.sha256((previous + "\n" + text).encode("utf-8")).hexdigest()


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS events (
            sequence INTEGER PRIMARY KEY,
            kind TEXT NOT NULL,
            trial_id TEXT NOT NULL,
            recorded_ms INTEGER NOT NULL,
            payload TEXT NOT NULL,
            previous_hash TEXT NOT NULL,
            digest TEXT NOT NULL UNIQUE
        );
        CREATE UNIQUE INDEX IF NOT EXISTS one_forecast_per_trial ON events(trial_id)
            WHERE kind = 'forecast';
        CREATE INDEX IF NOT EXISTS events_by_trial ON events(trial_id, sequence);
        CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
            BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
        CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
            BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
    """)
    return db


def append(path: Path, kind: str, trial_id: str, data: dict) -> dict:
    if not trial_id.strip():
        raise ValueError("trial ID is required")
    with closing(connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        recorded = time.time_ns() // 1_000_000
        trial = list(db.execute("SELECT * FROM events WHERE trial_id = ? ORDER BY sequence", (trial_id,)))
        if kind == "forecast":
            validate_forecast(data, recorded, trial)
        elif kind == "observation":
            validate_observation(data, recorded, trial)
        else:
            raise ValueError("unsupported ledger event")
        previous_event = db.execute("SELECT digest FROM events ORDER BY sequence DESC LIMIT 1").fetchone()
        previous = previous_event["digest"] if previous_event else ZERO_HASH
        payload = canonical({"kind": kind, "trial_id": trial_id, "recorded_ms": recorded, "data": data})
        digest = checksum(previous, payload)
        cursor = db.execute(
            "INSERT INTO events(kind, trial_id, recorded_ms, payload, previous_hash, digest) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (kind, trial_id, recorded, payload, previous, digest),
        )
        return {"sequence": cursor.lastrowid, "digest": digest, **json.loads(payload)}


def validate_forecast(data: dict, recorded: int, trial: list[sqlite3.Row]) -> None:
    if trial:
        raise ValueError("trial already exists")
    if data["eligible_at_ms"] <= recorded:
        raise ValueError("first eligible execution must be after the forecast is recorded")
    if data["quantity"] <= 0 or data["side"] not in {"buy", "sell"}:
        raise ValueError("positive quantity and a buy or sell side are required")
    if not data["product_id"].strip() or not data["model_id"].strip():
        raise ValueError("product and model ID are required")
    if not 0 <= data["probability"] <= 1:
        raise ValueError("forecast probability must be between zero and one")
    if "features" in data and (
        not isinstance(data["features"], list) or len(data["features"]) != len(FEATURES)
        or not all(isinstance(value, (int, float)) and math.isfinite(value)
                   for value in data["features"])
    ):
        raise ValueError("forecast feature vector has the wrong length or a non-finite value")
    if data["provenance"] not in {"manual_trial", "shadow", "fixture"}:
        raise ValueError("invalid forecast provenance")
    if data["provenance"] == "manual_trial" and (data.get("limit_millis") or 0) <= 0:
        raise ValueError("manual forecasts need a planned limit price")


def validate_observation(data: dict, recorded: int, trial: list[sqlite3.Row]) -> None:
    if not trial:
        raise ValueError("record the prediction before observing an order")
    forecast = json.loads(trial[0]["payload"])["data"]
    if forecast["provenance"] != "manual_trial":
        raise ValueError("manual outcomes require manual_trial provenance")
    state, timestamp, filled = data["state"], data["observed_at_ms"], data["filled"]
    if state not in TRIAL_STATES or not forecast["eligible_at_ms"] <= timestamp <= recorded:
        raise ValueError("invalid order state or observation time")
    if not 0 <= filled <= forecast["quantity"]:
        raise ValueError("filled quantity is outside the requested size")
    if len(trial) == 1:
        if state != "placed" or filled != 0:
            raise ValueError("the first observation must be placement with zero filled")
        if data.get("limit_millis") != forecast["limit_millis"] or data.get("quantity") != forecast["quantity"]:
            raise ValueError("observed price and size must match the precommitted order")
        return
    last = json.loads(trial[-1]["payload"])["data"]
    if last["state"].endswith("cancel") or last["filled"] == forecast["quantity"]:
        raise ValueError("order already ended")
    if state == "placed" or timestamp <= last["observed_at_ms"] or filled < last["filled"]:
        raise ValueError("observation times must advance and cumulative fills cannot decrease")


def read_events(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with closing(connect(path)) as db:
        return [dict(row) for row in db.execute("SELECT * FROM events ORDER BY sequence")]


def verify(path: Path) -> dict:
    records = read_events(path)
    previous = ZERO_HASH
    for number, row in enumerate(records, 1):
        payload = json.loads(row["payload"])
        metadata = (payload["kind"], payload["trial_id"], payload["recorded_ms"])
        if (row["sequence"] != number or row["previous_hash"] != previous
            or row["digest"] != checksum(previous, row["payload"])
            or metadata != (row["kind"], row["trial_id"], row["recorded_ms"])):
            raise ValueError(f"ledger verification failed at sequence {number}")
        previous = row["digest"]
    return {"events": len(records), "head": previous, "timestamp_provenance": "local_clock"}


def score_fills(path: Path, *, frozen_at_ms: int, baseline_probability: float, model_id: str) -> dict:
    """Score full fill in 60 minutes. Ambiguous intervals and early cancels stay unscored."""
    verify(path)
    if not 0 <= baseline_probability <= 1:
        raise ValueError("baseline probability must be between zero and one")
    trials: dict[str, list[dict]] = {}
    for row in read_events(path):
        event = json.loads(row["payload"])
        trials.setdefault(event["trial_id"], []).append(event)
    scores, baseline, omitted = [], [], 0
    bins = [{"orders": 0, "predicted_sum": 0.0, "full_fills": 0} for _ in range(5)]
    for events in trials.values():
        forecast = events[0]
        data = forecast["data"]
        if (forecast["recorded_ms"] < frozen_at_ms or data["provenance"] != "manual_trial"
            or data["model_id"] != model_id):
            continue
        observations = [event["data"] for event in events[1:]]
        label = full_fill_label(observations, data["quantity"])
        if label is None:
            omitted += 1
            continue
        prediction = data["probability"]
        scores.append((prediction - label) ** 2)
        baseline.append((baseline_probability - label) ** 2)
        bucket = bins[min(int(prediction * len(bins)), len(bins) - 1)]
        bucket["orders"] += 1
        bucket["predicted_sum"] += prediction
        bucket["full_fills"] += label
    return {
        "scored_orders": len(scores),
        "unresolved_or_censored_orders": omitted,
        "brier": sum(scores) / len(scores) if scores else None,
        "baseline_brier": sum(baseline) / len(baseline) if baseline else None,
        "frozen_at_ms": frozen_at_ms,
        "model_id": model_id,
        "baseline_probability": baseline_probability,
        "calibration": [
            {
                "bucket_start": index / len(bins),
                "bucket_end": (index + 1) / len(bins),
                "orders": bucket["orders"],
                "mean_prediction": bucket["predicted_sum"] / bucket["orders"] if bucket["orders"] else None,
                "observed_rate": bucket["full_fills"] / bucket["orders"] if bucket["orders"] else None,
            }
            for index, bucket in enumerate(bins)
        ],
        "timestamp_provenance": "local_clock",
    }


def full_fill_label(observations: list[dict], quantity: int) -> int | None:
    if not observations:
        return None
    horizon = observations[0]["observed_at_ms"] + 60 * 60_000
    for observation in observations[1:]:
        observed = observation["observed_at_ms"]
        if observation["filled"] == quantity:
            return 1 if observed <= horizon else None
        if observed >= horizon:
            return 0
        if observation["state"].endswith("cancel"):
            return None
    return None
