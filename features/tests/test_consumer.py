"""
Tests for the Stage 5 feature consumer scaffold.

These tests avoid live Redis/TimescaleDB dependencies and exercise the pure
processing contract: Redis payload parsing, five-tick label delay, 20-tick
history retention, restart recovery, and the explicit no-lookahead pipeline
guard.
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from features.compute import RawTick
import features.consumer as consumer
from features.consumer import (
    FeatureConsumerConfig,
    FeatureStreamProcessor,
    LookaheadViolation,
    RedisFeatureConsumer,
    TimescaleFeatureWriter,
    assert_no_lookahead_for_row,
    load_thresholds,
    parse_stream_fields,
)


def make_tick(
    idx: int,
    product_id: str = "ENCHANTED_IRON",
    buy_price: float | None = None,
) -> RawTick:
    bp = 100.0 + idx if buy_price is None else buy_price
    return RawTick(
        product_id=product_id,
        buy_price=bp,
        sell_price=bp * 0.95,
        buy_volume=1_000_000 + idx,
        sell_volume=900_000 + idx,
        buy_orders=50,
        sell_orders=45,
        timestamp=1_700_000_000_000 + idx * 20_000,
    )


def stream_fields_for(tick: RawTick, as_bytes: bool = False):
    payload = {
        "product_id": tick.product_id,
        "buy_price": tick.buy_price,
        "sell_price": tick.sell_price,
        "buy_volume": tick.buy_volume,
        "sell_volume": tick.sell_volume,
        "buy_orders": tick.buy_orders,
        "sell_orders": tick.sell_orders,
        "timestamp": tick.timestamp,
    }
    fields = {
        "product_id": tick.product_id,
        "data": json.dumps(payload),
    }
    if as_bytes:
        return {k.encode(): v.encode() for k, v in fields.items()}
    return fields


def test_parse_stream_fields_accepts_rust_ingestor_payload():
    tick = make_tick(3)
    parsed = parse_stream_fields(stream_fields_for(tick, as_bytes=True))

    assert parsed == tick


def test_parse_stream_fields_rejects_mismatched_product_id():
    tick = make_tick(0)
    fields = stream_fields_for(tick)
    fields["product_id"] = "DIFFERENT_ITEM"

    with pytest.raises(ValueError, match="does not match"):
        parse_stream_fields(fields)


def test_processor_delays_rows_until_five_future_ticks_exist():
    processor = FeatureStreamProcessor(flat_band_pct=0.005)

    emitted = []
    for idx in range(5):
        emitted.extend(processor.process_tick(make_tick(idx)))
    assert emitted == []

    emitted.extend(processor.process_tick(make_tick(5)))

    assert len(emitted) == 1
    assert emitted[0]["timestamp"] == make_tick(0).timestamp
    assert emitted[0]["label_direction_5t"] == "up"


def test_processor_keeps_twenty_tick_history_for_window_features():
    processor = FeatureStreamProcessor(flat_band_pct=0.005)
    emitted = []
    for idx in range(26):
        emitted.extend(processor.process_tick(make_tick(idx)))

    row_for_idx_20 = [row for row in emitted if row["timestamp"] == make_tick(20).timestamp][0]

    assert row_for_idx_20["momentum_20t"] is not None
    assert row_for_idx_20["volatility_20t"] is not None


def test_processor_buffers_each_product_independently():
    processor = FeatureStreamProcessor(flat_band_pct=0.005)
    emitted = []
    for idx in range(6):
        emitted.extend(processor.process_tick(make_tick(idx, product_id="ITEM_A")))
        emitted.extend(processor.process_tick(make_tick(idx, product_id="ITEM_B")))

    assert [row["product_id"] for row in emitted] == ["ITEM_A", "ITEM_B"]


def test_duplicate_timestamp_is_ignored():
    processor = FeatureStreamProcessor(flat_band_pct=0.005)
    tick = make_tick(0)

    assert processor.process_tick(tick) == []
    assert processor.process_tick(tick) == []


def test_out_of_order_tick_is_rejected():
    processor = FeatureStreamProcessor(flat_band_pct=0.005)
    processor.process_tick(make_tick(2))

    with pytest.raises(ValueError, match="Out-of-order"):
        processor.process_tick(make_tick(1))


def test_no_lookahead_guard_passes_for_current_feature_functions():
    ticks = [make_tick(idx) for idx in range(30)]

    assert_no_lookahead_for_row(ticks, idx=20, flat_band_pct=0.005)


def test_no_lookahead_guard_catches_future_read(monkeypatch):
    original = consumer.compute_feature_row

    def leaky_compute_feature_row(ticks, idx, flat_band_pct, max_gap_ms=None):
        row = original(ticks, idx, flat_band_pct, max_gap_ms)
        if idx + 1 < len(ticks):
            row["spread"] = ticks[idx + 1].buy_price
        return row

    monkeypatch.setattr(consumer, "compute_feature_row", leaky_compute_feature_row)

    with pytest.raises(LookaheadViolation, match="spread"):
        assert_no_lookahead_for_row([make_tick(idx) for idx in range(30)], 20, 0.005)


def test_flat_band_pct_must_be_explicit_non_negative():
    with pytest.raises(ValueError, match="non-negative"):
        FeatureStreamProcessor(flat_band_pct=-0.001)


def test_per_item_thresholds_filter_unconfigured_products():
    processor = FeatureStreamProcessor({"ITEM_A": 0.001})

    assert processor.accepts("ITEM_A")
    assert not processor.accepts("ITEM_B")
    with pytest.raises(KeyError, match="No flat-band threshold"):
        processor.process_tick(make_tick(0, product_id="ITEM_B"))


def test_load_thresholds_validates_json_mapping(tmp_path):
    path = tmp_path / "thresholds.json"
    path.write_text('{"ITEM_A": 0.001, "ITEM_B": 0.002}')

    assert load_thresholds(path) == {"ITEM_A": 0.001, "ITEM_B": 0.002}

    path.write_text("[]")
    with pytest.raises(ValueError, match="JSON object"):
        load_thresholds(path)


def test_timescale_writer_rejects_unsafe_table_name():
    with pytest.raises(ValueError, match="Invalid SQL table"):
        TimescaleFeatureWriter("postgresql://unused", "features; DROP TABLE features")

    with pytest.raises(ValueError, match="Invalid SQL table"):
        TimescaleFeatureWriter(
            "postgresql://unused",
            raw_table_name="ticks; DROP TABLE ticks",
        )


class RecordingWriter:
    def __init__(self):
        self.rows = []
        self.ticks = []

    def write_rows(self, rows):
        batch = list(rows)
        self.rows.extend(batch)
        return len(batch)

    def write_ticks(self, ticks):
        batch = list(ticks)
        self.ticks.extend(batch)
        return len(batch)

    def write_batch(self, ticks, rows):
        return self.write_ticks(ticks), self.write_rows(rows)


class RecordingRedis:
    def __init__(self):
        self.acknowledged = []

    def xack(self, stream, group, *message_ids):
        self.acknowledged.extend(message_ids)
        return len(message_ids)


class RecoveryRedis(RecordingRedis):
    def __init__(self, pending, history):
        super().__init__()
        self.pending = pending
        self.history = list(reversed(history))
        self.claimed = False

    def xautoclaim(self, **_kwargs):
        if self.claimed:
            return ("0-0", [], [])
        self.claimed = True
        return ("0-0", self.pending, [])

    def xrevrange(self, **_kwargs):
        return self.history


def test_redis_ack_waits_until_source_row_is_durable():
    writer = RecordingWriter()
    redis = RecordingRedis()
    config = FeatureConsumerConfig(
        redis_url="redis://unused",
        postgres_dsn="postgresql://unused",
        flat_band_pct={"ENCHANTED_IRON": 0.005},
    )
    worker = RedisFeatureConsumer(config, writer)

    for idx in range(5):
        worker._process_messages(
            redis,
            [(f"{idx}-0", stream_fields_for(make_tick(idx)))],
        )

    assert writer.rows == []
    assert writer.ticks == [make_tick(idx) for idx in range(5)]
    assert redis.acknowledged == []

    worker._process_messages(redis, [("5-0", stream_fields_for(make_tick(5)))])

    assert len(writer.rows) == 1
    assert writer.ticks == [make_tick(idx) for idx in range(6)]
    assert redis.acknowledged == ["0-0"]


def test_redis_does_not_ack_when_durable_write_fails():
    class FailingWriter(RecordingWriter):
        def write_batch(self, ticks, rows):
            raise RuntimeError("database unavailable")

    redis = RecordingRedis()
    worker = RedisFeatureConsumer(
        FeatureConsumerConfig(
            redis_url="redis://unused",
            postgres_dsn="postgresql://unused",
            flat_band_pct={"ENCHANTED_IRON": 0.005},
        ),
        FailingWriter(),
    )

    with pytest.raises(RuntimeError, match="database unavailable"):
        worker._process_messages(
            redis,
            [("0-0", stream_fields_for(make_tick(0)))],
        )

    assert redis.acknowledged == []


def test_restart_recovery_restores_twenty_acknowledged_history_ticks():
    writer = RecordingWriter()
    history = [
        (f"{idx}-0", stream_fields_for(make_tick(idx)))
        for idx in range(20)
    ]
    pending = [
        (f"{idx}-0", stream_fields_for(make_tick(idx)))
        for idx in range(20, 25)
    ]
    redis = RecoveryRedis(pending, history)
    worker = RedisFeatureConsumer(
        FeatureConsumerConfig(
            redis_url="redis://unused",
            postgres_dsn="postgresql://unused",
            flat_band_pct={"ENCHANTED_IRON": 0.005},
        ),
        writer,
    )

    worker._recover_pending(redis)

    assert writer.rows == []
    worker._process_messages(
        redis,
        [("25-0", stream_fields_for(make_tick(25)))],
    )
    recovered_row = writer.rows[0]
    assert recovered_row["timestamp"] == make_tick(20).timestamp
    assert recovered_row["momentum_20t"] is not None
    assert recovered_row["volatility_20t"] is not None
    assert redis.acknowledged == ["20-0"]


def test_restart_recovery_commits_extra_unacknowledged_ticks():
    writer = RecordingWriter()
    history = [
        (f"{idx}-0", stream_fields_for(make_tick(idx)))
        for idx in range(20)
    ]
    pending = [
        (f"{idx}-0", stream_fields_for(make_tick(idx)))
        for idx in range(20, 27)
    ]
    redis = RecoveryRedis(pending, history)
    worker = RedisFeatureConsumer(
        FeatureConsumerConfig(
            redis_url="redis://unused",
            postgres_dsn="postgresql://unused",
            flat_band_pct={"ENCHANTED_IRON": 0.005},
        ),
        writer,
    )

    worker._recover_pending(redis)

    assert [row["timestamp"] for row in writer.rows] == [
        make_tick(20).timestamp,
        make_tick(21).timestamp,
    ]
    assert all(row["momentum_20t"] is not None for row in writer.rows)
    assert redis.acknowledged == ["20-0", "21-0"]


def test_unconfigured_product_is_acknowledged_without_writing():
    writer = RecordingWriter()
    redis = RecordingRedis()
    worker = RedisFeatureConsumer(
        FeatureConsumerConfig(
            redis_url="redis://unused",
            postgres_dsn="postgresql://unused",
            flat_band_pct={"ITEM_A": 0.001},
        ),
        writer,
    )

    worker._process_messages(
        redis,
        [("1-0", stream_fields_for(make_tick(0, product_id="ITEM_B")))],
    )

    assert writer.rows == []
    assert redis.acknowledged == ["1-0"]


def test_zero_gap_seconds_disables_gap_filter():
    worker = RedisFeatureConsumer(
        FeatureConsumerConfig(
            redis_url="redis://unused",
            postgres_dsn="postgresql://unused",
            flat_band_pct=0.001,
            max_gap_seconds=0,
        ),
        RecordingWriter(),
    )

    assert worker.processor.max_gap_ms is None


# ---------------------------------------------------------------------------
# Gap-awareness tests
# ---------------------------------------------------------------------------

def make_tick_at_ms(idx: int, ts_ms: int, product_id: str = "ITEM_GAP") -> RawTick:
    bp = 100.0 + idx * 0.1
    return RawTick(
        product_id=product_id,
        buy_price=bp,
        sell_price=bp * 0.95,
        buy_volume=1_000_000,
        sell_volume=900_000,
        buy_orders=50,
        sell_orders=45,
        timestamp=ts_ms,
    )


def _series_with_gap(gap_after_idx: int, gap_ms: int, total: int = 30) -> list[RawTick]:
    """Build a tick series where one gap is inflated to gap_ms, all others are 20_000ms."""
    ticks = []
    ts = 1_700_000_000_000
    for i in range(total):
        ticks.append(make_tick_at_ms(i, ts))
        if i == gap_after_idx:
            ts += gap_ms
        else:
            ts += 20_000
    return ticks


def test_gap_above_threshold_nulls_20t_features():
    """A gap > max_gap_ms inside the 20-tick window → momentum_20t and volatility_20t are None."""
    # Place a 90s gap at tick 10 (inside the 20-tick window ending at idx=25)
    ticks = _series_with_gap(gap_after_idx=10, gap_ms=90_000, total=30)

    processor = FeatureStreamProcessor(flat_band_pct=0.005, max_gap_ms=60_000)
    rows = []
    for t in ticks:
        rows.extend(processor.process_tick(t))

    # Find a row where idx is well past the gap (tick 25 → the row for idx=20)
    row_25 = next(r for r in rows if r["timestamp"] == ticks[20].timestamp)
    assert row_25["momentum_20t"] is None, "gap in window must null momentum_20t"
    assert row_25["volatility_20t"] is None, "gap in window must null volatility_20t"
    # Point-in-time features and momentum_5t are unaffected
    assert row_25["mid_price"] is not None
    assert row_25["momentum_5t"] is not None


def test_gap_below_threshold_computes_normally():
    """A gap just at the threshold boundary (exactly max_gap_ms) does NOT null features."""
    # Gap of exactly 60s (not exceeding, so fine)
    ticks = _series_with_gap(gap_after_idx=10, gap_ms=60_000, total=30)

    processor = FeatureStreamProcessor(flat_band_pct=0.005, max_gap_ms=60_000)
    rows = []
    for t in ticks:
        rows.extend(processor.process_tick(t))

    row_25 = next(r for r in rows if r["timestamp"] == ticks[20].timestamp)
    assert row_25["momentum_20t"] is not None
    assert row_25["volatility_20t"] is not None


def test_gap_outside_window_does_not_null_features():
    """A large gap AFTER the checked index doesn't affect the backward 20-tick window."""
    # Gap at tick 26 — after idx=20, so it's outside the backward window [0..20] at that index.
    ticks = _series_with_gap(gap_after_idx=26, gap_ms=90_000, total=30)

    processor = FeatureStreamProcessor(flat_band_pct=0.005, max_gap_ms=60_000)
    rows = []
    for t in ticks:
        rows.extend(processor.process_tick(t))

    row_for_idx_20 = next(r for r in rows if r["timestamp"] == ticks[20].timestamp)
    assert row_for_idx_20["momentum_20t"] is not None
    assert row_for_idx_20["volatility_20t"] is not None


def test_no_gap_check_when_max_gap_ms_is_none():
    """max_gap_ms=None disables gap checking — large gaps compute normally."""
    ticks = _series_with_gap(gap_after_idx=10, gap_ms=300_000, total=30)

    processor = FeatureStreamProcessor(flat_band_pct=0.005, max_gap_ms=None)
    rows = []
    for t in ticks:
        rows.extend(processor.process_tick(t))

    row_25 = next(r for r in rows if r["timestamp"] == ticks[20].timestamp)
    assert row_25["momentum_20t"] is not None
    assert row_25["volatility_20t"] is not None
