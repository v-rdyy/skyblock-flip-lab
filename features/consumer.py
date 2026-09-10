"""
Stage 5 — Redis Streams feature consumer (SPEC §3 Layer 2 → Layer 3).

Consumes Layer 1 JSON ticks from the shared Redis stream, computes Layer 3
feature rows with the Stage 4 functions, and writes those rows to TimescaleDB.

The consumer intentionally delays each product by five ticks: label_direction_5t
is the only forward-looking column, so a row for tick t is not writable until
tick t+5 exists.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Protocol

from features.compute import (
    BACKWARD_ONLY_FEATURES,
    RawTick,
    compute_feature_row,
    max_gap_ms_in_window,
)
from features.healthcheck import mark_heartbeat


STREAM_KEY = "stream:bazaar"
DEFAULT_GROUP = "features"
DEFAULT_FEATURE_TABLE = "bazaar_features"
DEFAULT_RAW_TICK_TABLE = "bazaar_ticks"
DEFAULT_HEARTBEAT_KEY = "health:feature-consumer"
LOGGER = logging.getLogger(__name__)
DEFAULT_THRESHOLDS_PATH = Path(__file__).resolve().parent.parent / "data" / "thresholds.json"
RAW_TICK_COLUMNS = (
    "product_id",
    "timestamp",
    "buy_price",
    "sell_price",
    "buy_volume",
    "sell_volume",
    "buy_orders",
    "sell_orders",
)
FEATURE_COLUMNS = (
    "product_id",
    "timestamp",
    "mid_price",
    "spread",
    "spread_pct",
    "momentum_5t",
    "momentum_20t",
    "volatility_20t",
    "volume_imbalance",
    "label_direction_5t",
)


class LookaheadViolation(AssertionError):
    """Raised if a backward-only feature changes after future ticks are masked."""


class FeatureRowWriter(Protocol):
    def write_rows(self, rows: Iterable[Mapping[str, Any]]) -> int:
        """Persist feature rows and return the number written."""


class FeatureStoreWriter(FeatureRowWriter, Protocol):
    def write_ticks(self, ticks: Iterable[RawTick]) -> int:
        """Persist raw ticks and return the number written."""

    def write_batch(
        self,
        ticks: Iterable[RawTick],
        rows: Iterable[Mapping[str, Any]],
    ) -> tuple[int, int]:
        """Persist raw ticks and completed features in one transaction."""


@dataclass(frozen=True)
class FeatureConsumerConfig:
    redis_url: str
    postgres_dsn: str
    flat_band_pct: float | Mapping[str, float]
    stream_key: str = STREAM_KEY
    group_name: str = DEFAULT_GROUP
    consumer_name: str = field(default_factory=socket.gethostname)
    batch_count: int = 500
    block_ms: int = 5_000
    max_gap_seconds: int = 60
    heartbeat_key: str = DEFAULT_HEARTBEAT_KEY
    heartbeat_ttl_seconds: int = 90

    def __post_init__(self) -> None:
        _validate_thresholds(self.flat_band_pct)
        if self.max_gap_seconds < 0:
            raise ValueError("max_gap_seconds must be non-negative")
        if self.batch_count <= 0:
            raise ValueError("batch_count must be positive")
        if self.block_ms < 0:
            raise ValueError("block_ms must be non-negative")
        if self.heartbeat_ttl_seconds <= 0:
            raise ValueError("heartbeat TTL must be positive")


@dataclass
class ProductBuffer:
    ticks: list[RawTick] = field(default_factory=list)
    next_emit_idx: int = 0


def _validate_thresholds(thresholds: float | Mapping[str, float]) -> None:
    if isinstance(thresholds, Mapping):
        if not thresholds:
            raise ValueError("flat-band threshold mapping must not be empty")
        invalid = [
            product_id
            for product_id, value in thresholds.items()
            if not product_id or not isinstance(value, (int, float)) or value < 0
        ]
        if invalid:
            raise ValueError(
                "flat-band thresholds must have non-empty product ids and "
                f"non-negative numeric values; invalid: {', '.join(map(str, invalid))}"
            )
        return

    if not isinstance(thresholds, (int, float)) or thresholds < 0:
        raise ValueError("flat_band_pct must be a non-negative number")


def load_thresholds(path: str | Path) -> dict[str, float]:
    """Load empirically derived per-item flat bands from JSON."""
    with open(path) as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError("threshold file must contain a JSON object keyed by product_id")
    thresholds = {str(product_id): float(value) for product_id, value in payload.items()}
    _validate_thresholds(thresholds)
    return thresholds


def _decode(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return str(value)


def _stream_id_key(value: Any) -> tuple[int, int]:
    milliseconds, sequence = _decode(value).split("-", maxsplit=1)
    return int(milliseconds), int(sequence)


def parse_stream_fields(fields: Mapping[Any, Any]) -> RawTick:
    """
    Parse one Redis Stream entry from the Rust ingestor.

    Expected fields:
      product_id: item id
      data: JSON-serialized Layer 1 tick
    """
    normalized = {_decode(k): _decode(v) for k, v in fields.items()}
    if "data" not in normalized:
        raise ValueError("Redis stream entry is missing required 'data' field")

    payload = json.loads(normalized["data"])
    product_id = str(payload["product_id"])
    stream_product_id = normalized.get("product_id")
    if stream_product_id is not None and stream_product_id != product_id:
        raise ValueError(
            "Redis stream product_id does not match JSON payload product_id: "
            f"{stream_product_id!r} != {product_id!r}"
        )

    return RawTick(
        product_id=product_id,
        buy_price=float(payload["buy_price"]),
        sell_price=float(payload["sell_price"]),
        buy_volume=int(payload["buy_volume"]),
        sell_volume=int(payload["sell_volume"]),
        buy_orders=int(payload["buy_orders"]),
        sell_orders=int(payload["sell_orders"]),
        timestamp=int(payload["timestamp"]),
    )


def _future_sentinel_like(tick: RawTick) -> RawTick:
    return RawTick(
        product_id=tick.product_id,
        buy_price=999_999_999.0,
        sell_price=0.000001,
        buy_volume=0,
        sell_volume=999_999_999,
        buy_orders=0,
        sell_orders=0,
        timestamp=0,
    )


def assert_no_lookahead_for_row(
    ticks: list[RawTick],
    idx: int,
    flat_band_pct: float,
    max_gap_ms: Optional[int] = None,
) -> None:
    """
    Pipeline guard for SPEC §3/§9.

    Recomputes the same row after masking ticks[idx+1:] and verifies every
    backward-only column is unchanged. label_direction_5t is intentionally
    excluded because it is the one allowed forward-looking column.
    """
    row = compute_feature_row(ticks, idx, flat_band_pct, max_gap_ms)
    if idx + 1 >= len(ticks):
        masked = list(ticks)
    else:
        sentinel = _future_sentinel_like(ticks[idx])
        masked = list(ticks[: idx + 1]) + [sentinel] * (len(ticks) - idx - 1)
    masked_row = compute_feature_row(masked, idx, flat_band_pct, max_gap_ms)

    changed = [
        col for col in BACKWARD_ONLY_FEATURES
        if row[col] != masked_row[col]
    ]
    if changed:
        raise LookaheadViolation(
            "Backward-only feature(s) changed after future ticks were masked: "
            + ", ".join(changed)
        )


class FeatureStreamProcessor:
    """Pure processing core: ticks in, completed Layer 3 rows out."""

    def __init__(
        self,
        flat_band_pct: float | Mapping[str, float],
        max_gap_ms: Optional[int] = None,
    ) -> None:
        _validate_thresholds(flat_band_pct)
        self.flat_band_pct = flat_band_pct
        self.max_gap_ms = max_gap_ms
        self._buffers: dict[str, ProductBuffer] = {}

    def accepts(self, product_id: str) -> bool:
        return not isinstance(self.flat_band_pct, Mapping) or product_id in self.flat_band_pct

    def _threshold_for(self, product_id: str) -> float:
        if isinstance(self.flat_band_pct, Mapping):
            try:
                return float(self.flat_band_pct[product_id])
            except KeyError as exc:
                raise KeyError(f"No flat-band threshold configured for {product_id}") from exc
        return float(self.flat_band_pct)

    def process_tick(self, tick: RawTick) -> list[dict[str, Any]]:
        threshold = self._threshold_for(tick.product_id)
        state = self._buffers.setdefault(tick.product_id, ProductBuffer())

        if state.ticks and tick.timestamp < state.ticks[-1].timestamp:
            raise ValueError(
                f"Out-of-order tick for {tick.product_id}: "
                f"{tick.timestamp} < {state.ticks[-1].timestamp}"
            )
        if state.ticks and tick.timestamp == state.ticks[-1].timestamp:
            return []

        state.ticks.append(tick)

        return self._emit_ready_rows(tick.product_id, state, threshold)

    def restore_pending_history(
        self,
        product_id: str,
        history: list[RawTick],
        pending: list[RawTick],
    ) -> list[dict[str, Any]]:
        """Restore acknowledged context plus unacknowledged ticks after restart."""
        if product_id in self._buffers:
            raise ValueError(f"Processor state already exists for {product_id}")
        combined = history + pending
        if any(tick.product_id != product_id for tick in combined):
            raise ValueError(f"Recovery ticks do not all belong to {product_id}")
        if any(
            combined[idx].timestamp >= combined[idx + 1].timestamp
            for idx in range(len(combined) - 1)
        ):
            raise ValueError(f"Recovery ticks are not strictly ordered for {product_id}")

        state = ProductBuffer(ticks=combined, next_emit_idx=len(history))
        self._buffers[product_id] = state
        return self._emit_ready_rows(
            product_id,
            state,
            self._threshold_for(product_id),
        )

    def _emit_ready_rows(
        self,
        product_id: str,
        state: ProductBuffer,
        threshold: float,
    ) -> list[dict[str, Any]]:

        rows: list[dict[str, Any]] = []
        while state.next_emit_idx + 5 < len(state.ticks):
            idx = state.next_emit_idx
            assert_no_lookahead_for_row(state.ticks, idx, threshold, self.max_gap_ms)
            rows.append(compute_feature_row(state.ticks, idx, threshold, self.max_gap_ms))
            state.next_emit_idx += 1

        self._trim_emitted_history(state)
        return rows

    @staticmethod
    def _trim_emitted_history(state: ProductBuffer) -> None:
        # Keep 20 prior ticks before the next un-emitted tick so momentum_20t
        # and volatility_20t remain computable as soon as enough history exists.
        trim_count = max(0, state.next_emit_idx - 20)
        if trim_count:
            del state.ticks[:trim_count]
            state.next_emit_idx -= trim_count


class TimescaleFeatureWriter:
    """Writes raw ticks and Layer 3 feature rows to TimescaleDB."""

    def __init__(
        self,
        postgres_dsn: str,
        table_name: str = DEFAULT_FEATURE_TABLE,
        raw_table_name: str = DEFAULT_RAW_TICK_TABLE,
    ) -> None:
        for candidate in (table_name, raw_table_name):
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", candidate):
                raise ValueError(f"Invalid SQL table name: {candidate!r}")
        self.postgres_dsn = postgres_dsn
        self.table_name = table_name
        self.raw_table_name = raw_table_name

    def write_rows(self, rows: Iterable[Mapping[str, Any]]) -> int:
        return self.write_batch([], rows)[1]

    def write_ticks(self, ticks: Iterable[RawTick]) -> int:
        return self.write_batch(ticks, [])[0]

    def write_batch(
        self,
        ticks: Iterable[RawTick],
        rows: Iterable[Mapping[str, Any]],
    ) -> tuple[int, int]:
        tick_batch = list(ticks)
        row_batch = list(rows)
        if not tick_batch and not row_batch:
            return 0, 0

        import psycopg
        from psycopg import sql

        raw_query = self._upsert_query(
            sql,
            self.raw_table_name,
            RAW_TICK_COLUMNS,
        )
        feature_query = self._upsert_query(
            sql,
            self.table_name,
            FEATURE_COLUMNS,
        )
        tick_values = [
            (
                tick.product_id,
                tick.timestamp,
                tick.buy_price,
                tick.sell_price,
                tick.buy_volume,
                tick.sell_volume,
                tick.buy_orders,
                tick.sell_orders,
            )
            for tick in tick_batch
        ]
        row_values = [
            tuple(row[column] for column in FEATURE_COLUMNS)
            for row in row_batch
        ]

        with psycopg.connect(self.postgres_dsn) as conn:
            with conn.cursor() as cur:
                if tick_values:
                    cur.executemany(raw_query, tick_values)
                if row_values:
                    cur.executemany(feature_query, row_values)
            conn.commit()
        return len(tick_batch), len(row_batch)

    @staticmethod
    def _upsert_query(
        sql: Any,
        table_name: str,
        columns: tuple[str, ...],
    ) -> Any:
        placeholders = sql.SQL(", ").join(sql.Placeholder() for _ in columns)
        columns_sql = sql.SQL(", ").join(sql.Identifier(col) for col in columns)
        updates_sql = sql.SQL(", ").join(
            sql.SQL("{} = EXCLUDED.{}").format(sql.Identifier(col), sql.Identifier(col))
            for col in columns
            if col not in {"product_id", "timestamp"}
        )
        return sql.SQL(
            "INSERT INTO {} ({}) VALUES ({}) "
            "ON CONFLICT (product_id, timestamp) DO UPDATE SET {}"
        ).format(
            sql.Identifier(table_name),
            columns_sql,
            placeholders,
            updates_sql,
        )


class RedisFeatureConsumer:
    """
    Redis I/O shell around FeatureStreamProcessor.

    Accepted source messages are archived as raw ticks immediately and are
    acknowledged only when their corresponding feature rows have also been
    committed. The newest five messages per product therefore stay pending
    until their forward labels can be computed. On restart, the worker claims
    those pending messages and reloads the preceding 20 acknowledged ticks
    from the stream before reading new entries.
    """

    def __init__(
        self,
        config: FeatureConsumerConfig,
        writer: FeatureStoreWriter,
    ) -> None:
        self.config = config
        self.writer = writer
        self.processor = FeatureStreamProcessor(
            config.flat_band_pct,
            max_gap_ms=(
                None if config.max_gap_seconds == 0 else config.max_gap_seconds * 1000
            ),
        )
        self._pending_ids: dict[str, dict[int, Any]] = {}

    def run_forever(self) -> None:
        import redis

        client = redis.Redis.from_url(self.config.redis_url)
        self._ensure_group(client)
        self._recover_pending(client)
        self._heartbeat(client)
        LOGGER.info(
            "Feature consumer started on %s with group %s",
            self.config.stream_key,
            self.config.group_name,
        )

        while True:
            batches = client.xreadgroup(
                groupname=self.config.group_name,
                consumername=self.config.consumer_name,
                streams={self.config.stream_key: ">"},
                count=self.config.batch_count,
                block=self.config.block_ms,
            )
            for _stream, messages in batches:
                written = self._process_messages(client, messages)
                if written:
                    LOGGER.info("Committed %d feature rows", written)
            self._heartbeat(client)

    def _process_messages(self, client: Any, messages: Iterable[tuple[Any, Any]]) -> int:
        raw_ticks: list[RawTick] = []
        rows: list[dict[str, Any]] = []
        immediate_ack_ids: list[Any] = []
        durable_sources: list[tuple[str, int, Any]] = []

        for message_id, fields in messages:
            tick = parse_stream_fields(fields)

            if not self.processor.accepts(tick.product_id):
                immediate_ack_ids.append(message_id)
                continue

            product_pending = self._pending_ids.setdefault(tick.product_id, {})
            if tick.timestamp in product_pending:
                # The API can repeat one server timestamp across polls. The
                # first message owns the eventual row; later copies are safe
                # to acknowledge immediately.
                immediate_ack_ids.append(message_id)
                continue

            product_pending[tick.timestamp] = message_id
            raw_ticks.append(tick)
            emitted = self.processor.process_tick(tick)
            rows.extend(emitted)

            for row in emitted:
                timestamp = int(row["timestamp"])
                try:
                    source_id = product_pending[timestamp]
                except KeyError as exc:
                    raise RuntimeError(
                        "Feature row has no pending Redis source message: "
                        f"{tick.product_id}@{timestamp}"
                    ) from exc
                durable_sources.append((tick.product_id, timestamp, source_id))

        _ticks_written, written = self.writer.write_batch(raw_ticks, rows)
        ack_ids = immediate_ack_ids + [source_id for _, _, source_id in durable_sources]
        if ack_ids:
            client.xack(self.config.stream_key, self.config.group_name, *ack_ids)

        for product_id, timestamp, _source_id in durable_sources:
            del self._pending_ids[product_id][timestamp]

        return written

    def _recover_pending(self, client: Any) -> None:
        """Claim pending messages and rebuild their backward-only context."""
        start_id: Any = "0-0"
        claimed: list[tuple[Any, Any]] = []
        while True:
            result = client.xautoclaim(
                name=self.config.stream_key,
                groupname=self.config.group_name,
                consumername=self.config.consumer_name,
                min_idle_time=0,
                start_id=start_id,
                count=self.config.batch_count,
            )
            next_start, messages = result[0], result[1]
            if messages:
                claimed.extend(messages)

            decoded_next = _decode(next_start)
            if decoded_next == "0-0" or (not messages and decoded_next == _decode(start_id)):
                break
            start_id = next_start

        if not claimed:
            return

        pending_by_product: dict[str, list[tuple[Any, RawTick]]] = {}
        immediate_ack_ids: list[Any] = []
        for message_id, fields in claimed:
            tick = parse_stream_fields(fields)
            if not self.processor.accepts(tick.product_id):
                immediate_ack_ids.append(message_id)
                continue

            entries = pending_by_product.setdefault(tick.product_id, [])
            if any(existing.timestamp == tick.timestamp for _, existing in entries):
                immediate_ack_ids.append(message_id)
                continue
            entries.append((message_id, tick))

        if immediate_ack_ids:
            client.xack(
                self.config.stream_key,
                self.config.group_name,
                *immediate_ack_ids,
            )
        if not pending_by_product:
            return

        earliest_id = min(
            (message_id for entries in pending_by_product.values() for message_id, _ in entries),
            key=_stream_id_key,
        )
        history_by_product = self._load_recovery_history(
            client,
            earliest_id,
            set(pending_by_product),
        )

        rows: list[dict[str, Any]] = []
        durable_sources: list[tuple[str, int, Any]] = []
        for product_id, entries in pending_by_product.items():
            entries.sort(key=lambda entry: entry[1].timestamp)
            first_pending_timestamp = entries[0][1].timestamp
            history = [
                tick
                for tick in history_by_product.get(product_id, [])
                if tick.timestamp < first_pending_timestamp
            ][-20:]
            pending_ticks = [tick for _, tick in entries]
            product_pending = self._pending_ids.setdefault(product_id, {})
            product_pending.update(
                (tick.timestamp, message_id) for message_id, tick in entries
            )

            emitted = self.processor.restore_pending_history(
                product_id,
                history,
                pending_ticks,
            )
            rows.extend(emitted)
            durable_sources.extend(
                (product_id, int(row["timestamp"]), product_pending[int(row["timestamp"])])
                for row in emitted
            )

        pending_ticks = [
            tick
            for entries in pending_by_product.values()
            for _message_id, tick in entries
        ]
        self.writer.write_batch(pending_ticks, rows)
        ack_ids = [source_id for _, _, source_id in durable_sources]
        if ack_ids:
            client.xack(self.config.stream_key, self.config.group_name, *ack_ids)
        for product_id, timestamp, _source_id in durable_sources:
            del self._pending_ids[product_id][timestamp]

    def _load_recovery_history(
        self,
        client: Any,
        before_id: Any,
        product_ids: set[str],
    ) -> dict[str, list[RawTick]]:
        histories: dict[str, dict[int, RawTick]] = {
            product_id: {} for product_id in product_ids
        }
        remaining = set(product_ids)
        cursor = f"({_decode(before_id)}"
        scan_count = max(5_000, self.config.batch_count)

        while remaining:
            messages = client.xrevrange(
                name=self.config.stream_key,
                max=cursor,
                min="-",
                count=scan_count,
            )
            if not messages:
                break
            for _message_id, fields in messages:
                tick = parse_stream_fields(fields)
                if tick.product_id not in remaining:
                    continue
                histories[tick.product_id].setdefault(tick.timestamp, tick)
                if len(histories[tick.product_id]) >= 20:
                    remaining.remove(tick.product_id)
            cursor = f"({_decode(messages[-1][0])}"

        return {
            product_id: sorted(ticks.values(), key=lambda tick: tick.timestamp)
            for product_id, ticks in histories.items()
        }

    def _ensure_group(self, client: Any) -> None:
        try:
            client.xgroup_create(
                name=self.config.stream_key,
                groupname=self.config.group_name,
                id="0-0",
                mkstream=True,
            )
        except Exception as exc:
            message = str(exc).lower()
            if "busygroup" not in message:
                raise

    def _heartbeat(self, client: Any) -> None:
        mark_heartbeat(
            client,
            self.config.heartbeat_key,
            self.config.heartbeat_ttl_seconds,
        )


def _configured_thresholds(
    flat_band_pct: Optional[float],
    thresholds_path: Optional[str | Path],
) -> float | Mapping[str, float]:
    if flat_band_pct is not None and thresholds_path is not None:
        raise ValueError("configure either one flat band or a thresholds file, not both")
    if flat_band_pct is not None:
        _validate_thresholds(flat_band_pct)
        return flat_band_pct
    return load_thresholds(thresholds_path or DEFAULT_THRESHOLDS_PATH)


def config_from_env() -> FeatureConsumerConfig:
    threshold_path = os.environ.get("FEATURE_THRESHOLDS_PATH")
    scalar_threshold = (
        float(os.environ["FLAT_BAND_PCT"])
        if "FLAT_BAND_PCT" in os.environ
        else None
    )
    thresholds = _configured_thresholds(scalar_threshold, threshold_path)

    max_gap_seconds = int(os.environ.get("MAX_GAP_SECONDS", "60"))

    return FeatureConsumerConfig(
        redis_url=os.environ.get("REDIS_URL", "redis://127.0.0.1:6379"),
        postgres_dsn=os.environ["POSTGRES_DSN"],
        flat_band_pct=thresholds,
        stream_key=os.environ.get("BAZAAR_STREAM", STREAM_KEY),
        group_name=os.environ.get("FEATURE_CONSUMER_GROUP", DEFAULT_GROUP),
        consumer_name=os.environ.get("FEATURE_CONSUMER_NAME", socket.gethostname()),
        max_gap_seconds=max_gap_seconds,
        heartbeat_key=os.environ.get(
            "FEATURE_CONSUMER_HEARTBEAT_KEY",
            DEFAULT_HEARTBEAT_KEY,
        ),
    )


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    parser = argparse.ArgumentParser(description="Consume Bazaar ticks into Timescale features")
    parser.add_argument("--redis-url", default=os.environ.get("REDIS_URL", "redis://127.0.0.1:6379"))
    parser.add_argument("--postgres-dsn", default=os.environ.get("POSTGRES_DSN"))
    threshold_group = parser.add_mutually_exclusive_group()
    threshold_group.add_argument("--flat-band-pct", type=float, default=None)
    threshold_group.add_argument(
        "--thresholds-file",
        default=os.environ.get("FEATURE_THRESHOLDS_PATH"),
        help=f"Per-item threshold JSON (default: {DEFAULT_THRESHOLDS_PATH})",
    )
    parser.add_argument("--stream-key", default=os.environ.get("BAZAAR_STREAM", STREAM_KEY))
    parser.add_argument("--group-name", default=os.environ.get("FEATURE_CONSUMER_GROUP", DEFAULT_GROUP))
    parser.add_argument("--consumer-name", default=os.environ.get("FEATURE_CONSUMER_NAME", socket.gethostname()))
    parser.add_argument("--table-name", default=os.environ.get("FEATURE_TABLE", DEFAULT_FEATURE_TABLE))
    parser.add_argument(
        "--raw-table-name",
        default=os.environ.get("RAW_TICK_TABLE", DEFAULT_RAW_TICK_TABLE),
    )
    parser.add_argument(
        "--heartbeat-key",
        default=os.environ.get(
            "FEATURE_CONSUMER_HEARTBEAT_KEY",
            DEFAULT_HEARTBEAT_KEY,
        ),
    )
    parser.add_argument(
        "--max-gap-seconds",
        type=int,
        default=int(os.environ.get("MAX_GAP_SECONDS", "60")),
        help="Emit None for momentum_20t/volatility_20t when any gap in the 20-tick window "
             "exceeds this many seconds (default: 60). Set 0 to disable.",
    )
    args = parser.parse_args()

    scalar_threshold = args.flat_band_pct
    if scalar_threshold is None and "FLAT_BAND_PCT" in os.environ:
        scalar_threshold = float(os.environ["FLAT_BAND_PCT"])
    try:
        thresholds = _configured_thresholds(scalar_threshold, args.thresholds_file)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if not args.postgres_dsn:
        raise SystemExit("--postgres-dsn or POSTGRES_DSN is required")

    config = FeatureConsumerConfig(
        redis_url=args.redis_url,
        postgres_dsn=args.postgres_dsn,
        flat_band_pct=thresholds,
        stream_key=args.stream_key,
        group_name=args.group_name,
        consumer_name=args.consumer_name,
        max_gap_seconds=args.max_gap_seconds,
        heartbeat_key=args.heartbeat_key,
    )
    consumer = RedisFeatureConsumer(
        config,
        TimescaleFeatureWriter(
            args.postgres_dsn,
            table_name=args.table_name,
            raw_table_name=args.raw_table_name,
        ),
    )
    try:
        consumer.run_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
