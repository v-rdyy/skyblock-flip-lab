from __future__ import annotations

import json

import pytest

from features.events import DAY_MS, add_event_features, event_features_at, load_event_calendar


def _calendar(tmp_path, events):
    path = tmp_path / "events.json"
    path.write_text(json.dumps({"schema_version": 1, "events": events}))
    return path


def _event(**overrides):
    event = {
        "event_id": "event-1",
        "name": "Test Event",
        "event_type": "farming_change",
        "published_at": "2026-01-01T00:00:00Z",
        "effective_at": "2026-01-01T00:00:00Z",
        "affected_product_ids": ["TEST"],
        "source_url": "https://example.com/event",
        "source_title": "Official event",
        "rationale": "A documented market input changed.",
    }
    event.update(overrides)
    return event


def test_calendar_validates_sources_products_and_causal_dates(tmp_path) -> None:
    events = load_event_calendar(_calendar(tmp_path, [_event()]), ["TEST"])
    assert events[0].event_id == "event-1"

    with pytest.raises(ValueError, match="unknown products"):
        load_event_calendar(_calendar(tmp_path, [_event()]), ["OTHER"])
    with pytest.raises(ValueError, match="public HTTPS source"):
        load_event_calendar(
            _calendar(tmp_path, [_event(source_url="")]),
            ["TEST"],
        )
    with pytest.raises(ValueError, match="effective before"):
        load_event_calendar(
            _calendar(
                tmp_path,
                [
                    _event(
                        published_at="2026-01-02T00:00:00Z",
                        effective_at="2026-01-01T00:00:00Z",
                    )
                ],
            ),
            ["TEST"],
        )


def test_future_announcement_cannot_change_historical_features(tmp_path) -> None:
    timestamp = 1_767_312_000_000
    public_event = _event(
        published_at="2026-01-01T00:00:00Z",
        effective_at="2026-01-03T00:00:00Z",
    )
    future_secret = _event(
        event_id="future-secret",
        published_at="2026-01-04T00:00:00Z",
        effective_at="2026-01-05T00:00:00Z",
    )
    public = load_event_calendar(_calendar(tmp_path, [public_event]), ["TEST"])
    both = load_event_calendar(
        _calendar(tmp_path, [public_event, future_secret]),
        ["TEST"],
    )

    assert event_features_at("TEST", timestamp, public) == event_features_at(
        "TEST", timestamp, both
    )
    assert event_features_at("TEST", timestamp, both)[
        "event_days_until_next_known"
    ] == 1.0


def test_event_features_track_last_type_recency_and_product_scope(tmp_path) -> None:
    events = load_event_calendar(_calendar(tmp_path, [_event()]), ["TEST", "OTHER"])
    event_time = events[0].effective_at_ms

    values = event_features_at("TEST", event_time + 2 * DAY_MS, events)
    assert values["event_days_since_last"] == 2.0
    assert values["event_count_30d"] == 1.0
    assert values["event_within_24h"] == 0.0
    assert values["last_event_is_farming_change"] == 1.0
    assert values["last_event_is_global_boost"] == 0.0
    assert event_features_at("OTHER", event_time + DAY_MS, events)[
        "event_days_since_last"
    ] is None


def test_row_augmentation_preserves_identity_and_order(tmp_path) -> None:
    events = load_event_calendar(_calendar(tmp_path, [_event()]), ["TEST"])
    rows = [
        {"product_id": "TEST", "timestamp": events[0].effective_at_ms + offset}
        for offset in (0, DAY_MS)
    ]

    enriched = add_event_features(rows, events)

    assert [(row["product_id"], row["timestamp"]) for row in enriched] == [
        (row["product_id"], row["timestamp"]) for row in rows
    ]
    assert enriched[0]["event_within_24h"] == 1.0
    assert "event_days_since_last" not in rows[0]
