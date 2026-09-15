"""Causal features derived from the versioned public event calendar."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence


DAY_MS = 24 * 60 * 60 * 1_000
EVENT_TYPES = ("content_release", "farming_change", "global_boost")
EVENT_FEATURE_COLUMNS = (
    "event_days_since_last",
    "event_days_until_next_known",
    "event_count_30d",
    "event_within_24h",
    "last_event_is_content_release",
    "last_event_is_farming_change",
    "last_event_is_global_boost",
)


@dataclass(frozen=True)
class MarketEvent:
    event_id: str
    name: str
    event_type: str
    published_at_ms: int
    effective_at_ms: int
    affected_product_ids: tuple[str, ...]
    source_url: str
    source_title: str
    rationale: str


def _parse_utc_ms(value: Any, field: str) -> int:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError(f"{field} must be an ISO-8601 UTC timestamp ending in Z")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"invalid {field}: {value!r}") from exc
    return int(parsed.timestamp() * 1_000)


def load_event_calendar(
    path: str | Path,
    product_ids: Sequence[str] | None = None,
) -> list[MarketEvent]:
    with Path(path).open() as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise ValueError("event calendar must be an object with schema_version 1")
    raw_events = payload.get("events")
    if not isinstance(raw_events, list):
        raise ValueError("event calendar events must be an array")

    allowed_products = set(product_ids) if product_ids is not None else None
    events: list[MarketEvent] = []
    seen_ids: set[str] = set()
    for raw in raw_events:
        if not isinstance(raw, Mapping):
            raise ValueError("each event must be an object")
        event_id = str(raw.get("event_id", "")).strip()
        if not event_id or event_id in seen_ids:
            raise ValueError(f"event_id must be non-empty and unique: {event_id!r}")
        seen_ids.add(event_id)
        event_type = str(raw.get("event_type", ""))
        if event_type not in EVENT_TYPES:
            raise ValueError(f"unsupported event_type for {event_id}: {event_type!r}")
        published_at_ms = _parse_utc_ms(raw.get("published_at"), "published_at")
        effective_at_ms = _parse_utc_ms(raw.get("effective_at"), "effective_at")
        if published_at_ms > effective_at_ms:
            raise ValueError(f"{event_id} cannot be effective before it was public")
        affected = raw.get("affected_product_ids")
        if (
            not isinstance(affected, list)
            or not affected
            or not all(isinstance(value, str) and value for value in affected)
            or len(affected) != len(set(affected))
        ):
            raise ValueError(f"{event_id} affected_product_ids must be non-empty and unique")
        unknown = set(affected) - allowed_products if allowed_products is not None else set()
        if unknown:
            raise ValueError(f"{event_id} references unknown products: {sorted(unknown)}")
        source_url = str(raw.get("source_url", ""))
        source_title = str(raw.get("source_title", "")).strip()
        rationale = str(raw.get("rationale", "")).strip()
        name = str(raw.get("name", "")).strip()
        if not source_url.startswith("https://") or not source_title:
            raise ValueError(f"{event_id} must cite a public HTTPS source and title")
        if not name or not rationale:
            raise ValueError(f"{event_id} must include a name and affected-product rationale")
        events.append(
            MarketEvent(
                event_id=event_id,
                name=name,
                event_type=event_type,
                published_at_ms=published_at_ms,
                effective_at_ms=effective_at_ms,
                affected_product_ids=tuple(affected),
                source_url=source_url,
                source_title=source_title,
                rationale=rationale,
            )
        )

    if events != sorted(events, key=lambda event: (event.effective_at_ms, event.event_id)):
        raise ValueError("events must be sorted by effective_at and event_id")
    return events


def event_features_at(
    product_id: str,
    timestamp_ms: int,
    events: Sequence[MarketEvent],
) -> dict[str, float | None]:
    relevant_known = [
        event
        for event in events
        if product_id in event.affected_product_ids
        and event.published_at_ms <= timestamp_ms
    ]
    occurred = [
        event for event in relevant_known if event.effective_at_ms <= timestamp_ms
    ]
    upcoming = [
        event for event in relevant_known if event.effective_at_ms > timestamp_ms
    ]
    last_event = max(occurred, key=lambda event: event.effective_at_ms, default=None)
    next_event = min(upcoming, key=lambda event: event.effective_at_ms, default=None)
    days_since = (
        (timestamp_ms - last_event.effective_at_ms) / DAY_MS
        if last_event is not None
        else None
    )
    days_until = (
        (next_event.effective_at_ms - timestamp_ms) / DAY_MS
        if next_event is not None
        else None
    )
    recent_count = sum(
        timestamp_ms - event.effective_at_ms <= 30 * DAY_MS for event in occurred
    )
    values: dict[str, float | None] = {
        "event_days_since_last": days_since,
        "event_days_until_next_known": days_until,
        "event_count_30d": float(recent_count),
        "event_within_24h": float(days_since is not None and days_since <= 1.0),
    }
    for event_type in EVENT_TYPES:
        values[f"last_event_is_{event_type}"] = float(
            last_event is not None and last_event.event_type == event_type
        )
    return values


def add_event_features(
    rows: Sequence[Mapping[str, Any]],
    events: Sequence[MarketEvent],
) -> list[dict[str, Any]]:
    enriched = []
    for source in rows:
        row = dict(source)
        row.update(
            event_features_at(
                str(row["product_id"]),
                int(row["timestamp"]),
                events,
            )
        )
        enriched.append(row)
    return enriched
