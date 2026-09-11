from __future__ import annotations

from datetime import datetime, timezone

import pytest

from features.compute import RawTick
from scripts.backfill_coflnet import (
    CoflnetTick,
    compare_overlap,
    parse_history,
    parse_timestamp_ms,
    summarize_timestamps,
)


def _ms(value: str) -> int:
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1_000)


def _payload(timestamp: str, buy: float = 101.0, sell: float = 99.0) -> dict:
    return {
        "buy": buy,
        "sell": sell,
        "buyVolume": 1_000,
        "sellVolume": 800,
        "timestamp": timestamp,
    }


def test_parse_timestamp_treats_documented_naive_values_as_utc() -> None:
    timestamp, was_naive = parse_timestamp_ms("2026-06-12T02:00:00")

    assert timestamp == _ms("2026-06-12T02:00:00Z")
    assert was_naive is True


def test_parse_history_maps_available_fields_and_marks_order_counts_unknown() -> None:
    start = _ms("2026-06-12T00:00:00Z")
    end = _ms("2026-06-13T00:00:00Z")

    rows, stats = parse_history(
        "TEST_ITEM",
        [_payload("2026-06-12T02:00:00")],
        start,
        end,
    )

    assert stats["rejected_rows"] == 0
    assert rows[0].tick == RawTick(
        product_id="TEST_ITEM",
        buy_price=101.0,
        sell_price=99.0,
        buy_volume=1_000,
        sell_volume=800,
        buy_orders=0,
        sell_orders=0,
        timestamp=_ms("2026-06-12T02:00:00Z"),
    )
    assert rows[0].timestamp_was_naive is True


def test_parse_history_rejects_inverted_prices_and_deduplicates_timestamps() -> None:
    start = _ms("2026-06-12T00:00:00Z")
    end = _ms("2026-06-13T00:00:00Z")
    rows, stats = parse_history(
        "TEST_ITEM",
        [
            _payload("2026-06-12T02:00:00"),
            _payload("2026-06-12T02:00:00"),
            _payload("2026-06-12T04:00:00", buy=98.0, sell=99.0),
        ],
        start,
        end,
    )

    assert len(rows) == 1
    assert stats["duplicate_timestamps"] == 1
    assert stats["rejected_rows"] == 1
    assert stats["rejected_inverted_prices"] == 1


def test_parse_history_records_missing_source_fields() -> None:
    start = _ms("2026-06-12T00:00:00Z")
    end = _ms("2026-06-13T00:00:00Z")
    row = _payload("2026-06-12T02:00:00")
    row["sellVolume"] = None

    rows, stats = parse_history("TEST_ITEM", [row], start, end)

    assert rows == []
    assert stats["rejected_rows"] == 1
    assert stats["rejected_missing_fields"] == 1


def test_timestamp_summary_reports_real_gaps() -> None:
    rows = [
        CoflnetTick(
            RawTick("TEST", 101.0, 99.0, 10, 10, 0, 0, timestamp),
            True,
        )
        for timestamp in (0, 7_200_000, 28_800_000)
    ]

    summary = summarize_timestamps(rows, expected_interval_ms=7_200_000)

    assert summary["median_interval_ms"] == 14_400_000
    assert summary["gap_count"] == 1
    assert summary["largest_gap_ms"] == 21_600_000


def test_overlap_uses_nearest_live_tick_and_reports_relative_error() -> None:
    source = [
        CoflnetTick(
            RawTick("TEST", 100.0, 90.0, 1_000, 500, 0, 0, 10_000),
            True,
        )
    ]
    live = [RawTick("TEST", 100.0, 90.0, 1_000, 500, 5, 5, 10_500)]

    result = compare_overlap(source, live, tolerance_ms=1_000)

    assert result["matched_rows"] == 1
    assert result["median_time_offset_ms"] == 500
    assert result["median_price_relative_error"] == pytest.approx(0.0)
    assert result["median_volume_relative_error"] == pytest.approx(0.0)
