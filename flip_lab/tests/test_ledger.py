import sqlite3

import pytest

from flip_lab import fill_model, ledger


def trial_data(**updates):
    return {
        "product_id": "TEST_ITEM", "quantity": 100, "limit_millis": 2000, "side": "buy",
        "eligible_at_ms": 11_000, "probability": 0.7, "model_id": "test-model",
        "provenance": "manual_trial", **updates,
    }


def record(path, trial_id, state, observed_at_ms, filled):
    return ledger.append(path, "observation", trial_id, {
        "state": state, "observed_at_ms": observed_at_ms, "filled": filled,
        "limit_millis": 2000, "quantity": 100,
    })


def test_prospective_test_and_local_chain(monkeypatch, tmp_path):
    path = tmp_path / "ledger.sqlite"
    monkeypatch.setattr(ledger.time, "time_ns", lambda: 10_000_000_000)
    with pytest.raises(ValueError, match="after the forecast"):
        ledger.append(path, "forecast", "too-late", trial_data(eligible_at_ms=10_000))
    ledger.append(path, "forecast", "trial", trial_data())
    monkeypatch.setattr(ledger.time, "time_ns", lambda: 4_000_000_000_000)
    record(path, "trial", "placed", 11_000, 0)
    record(path, "trial", "observed", 60_000, 100)
    result = ledger.score_fills(path, frozen_at_ms=10_000, baseline_probability=.5, model_id="test-model")
    assert result["scored_orders"] == 1
    assert result["brier"] == pytest.approx(.09)
    assert result["baseline_brier"] == pytest.approx(.25)
    assert ledger.verify(path)["timestamp_provenance"] == "local_clock"
    with sqlite3.connect(path) as db, pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("UPDATE events SET digest = 'changed' WHERE sequence = 1")


def test_unobservable_or_early_cancelled_orders_do_not_become_negative_labels():
    placed = {"observed_at_ms": 100, "state": "placed", "filled": 0}
    partial = {"observed_at_ms": 1000, "state": "observed", "filled": 80}
    full_after_deadline = {"observed_at_ms": 3_700_000, "state": "observed", "filled": 100}
    market_cancel = {"observed_at_ms": 2000, "state": "market_cancel", "filled": 80}
    partial_at_deadline = {"observed_at_ms": 3_600_100, "state": "scheduled_cancel", "filled": 80}
    assert ledger.full_fill_label([placed, partial, full_after_deadline], 100) is None
    assert ledger.full_fill_label([placed, partial, market_cancel], 100) is None
    assert ledger.full_fill_label([placed, partial, partial_at_deadline], 100) == 0


def test_training_reports_missing_labels_instead_of_producing_a_fake_model(tmp_path):
    with pytest.raises(ValueError, match="0 usable trials"):
        fill_model.fit(tmp_path / "empty.sqlite", 10_000)


def test_fits_only_labels_with_observations_available_before_cutoff(monkeypatch, tmp_path):
    path = tmp_path / "ledger.sqlite"
    monkeypatch.setattr(ledger.time, "time_ns", lambda: 10_000_000_000)
    features = [1.0, 1.0, 0.25, 0.1, 0.0]
    for trial in ("filled", "unfilled", "too-late"):
        ledger.append(path, "forecast", trial, trial_data(features=features))
    monkeypatch.setattr(ledger.time, "time_ns", lambda: 3_700_000_000_000)
    for trial in ("filled", "unfilled", "too-late"):
        record(path, trial, "placed", 11_000, 0)
    record(path, "filled", "observed", 60_000, 100)
    record(path, "unfilled", "scheduled_cancel", 3_611_000, 0)
    monkeypatch.setattr(ledger.time, "time_ns", lambda: 5_000_000_000_000)
    record(path, "too-late", "observed", 100_000, 100)
    model = fill_model.fit(path, 4_000_000)
    assert model["training_orders"] == 2
    assert model["filled_orders"] == 1
    assert fill_model.probability(model, features) == pytest.approx(0.5)
