"""Durably archive selected Layer 1 Redis ticks independently of labels."""

from __future__ import annotations

import argparse
import json
import logging
import os
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Protocol

from features.compute import RawTick
from features.consumer import (
    DEFAULT_RAW_TICK_TABLE,
    STREAM_KEY,
    TimescaleFeatureWriter,
    parse_stream_fields,
)
from features.healthcheck import mark_heartbeat

DEFAULT_GROUP = "raw-archive"
DEFAULT_PRODUCTS_PATH = Path(__file__).resolve().parent.parent / "data" / "products.json"
DEFAULT_HEARTBEAT_KEY = "health:raw-archive"
LOGGER = logging.getLogger(__name__)


def _decode(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return str(value)


class RawTickWriter(Protocol):
    def write_ticks(self, ticks: Iterable[RawTick]) -> int:
        """Persist raw ticks and return the number written."""


@dataclass(frozen=True)
class RawArchiverConfig:
    redis_url: str
    postgres_dsn: str
    product_ids: frozenset[str]
    stream_key: str = STREAM_KEY
    group_name: str = DEFAULT_GROUP
    consumer_name: str = field(default_factory=socket.gethostname)
    batch_count: int = 2_000
    block_ms: int = 5_000
    coalesce_ms: int = 250
    heartbeat_key: str = DEFAULT_HEARTBEAT_KEY
    heartbeat_ttl_seconds: int = 90

    def __post_init__(self) -> None:
        if not self.product_ids:
            raise ValueError("raw archive product set must not be empty")
        if self.batch_count <= 0:
            raise ValueError("batch_count must be positive")
        if self.block_ms < 0:
            raise ValueError("block_ms must be non-negative")
        if self.coalesce_ms <= 0:
            raise ValueError("coalesce_ms must be positive")
        if self.heartbeat_ttl_seconds <= 0:
            raise ValueError("heartbeat TTL must be positive")


def load_product_ids(path: str | Path) -> frozenset[str]:
    with open(path) as handle:
        payload = json.load(handle)
    if (
        not isinstance(payload, list)
        or not payload
        or any(not isinstance(product_id, str) or not product_id for product_id in payload)
    ):
        raise ValueError("product file must contain a non-empty JSON list of product ids")
    if len(payload) != len(set(payload)):
        raise ValueError("product file contains duplicate product ids")
    return frozenset(payload)


class RedisRawTickArchiver:
    def __init__(self, config: RawArchiverConfig, writer: RawTickWriter) -> None:
        self.config = config
        self.writer = writer

    def run_forever(self) -> None:
        import redis

        client = redis.Redis.from_url(self.config.redis_url)
        self._ensure_group(client)
        self._recover_pending(client)
        self._heartbeat(client)
        LOGGER.info(
            "Raw tick archiver started for %d products on %s",
            len(self.config.product_ids),
            self.config.stream_key,
        )

        while True:
            batches = client.xreadgroup(
                groupname=self.config.group_name,
                consumername=self.config.consumer_name,
                streams={self.config.stream_key: ">"},
                count=self.config.batch_count,
                block=self.config.block_ms,
            )
            messages = self._coalesce_messages(client, batches)
            if messages:
                self._process_messages(client, messages)
            self._heartbeat(client)

    def _coalesce_messages(
        self,
        client: Any,
        batches: Iterable[tuple[Any, Iterable[tuple[Any, Any]]]],
    ) -> list[tuple[Any, Any]]:
        messages = [
            message
            for _stream, stream_messages in batches
            for message in stream_messages
        ]
        if not messages:
            return messages

        while len(messages) < self.config.batch_count:
            more_batches = client.xreadgroup(
                groupname=self.config.group_name,
                consumername=self.config.consumer_name,
                streams={self.config.stream_key: ">"},
                count=self.config.batch_count - len(messages),
                block=self.config.coalesce_ms,
            )
            more_messages = [
                message
                for _stream, stream_messages in more_batches
                for message in stream_messages
            ]
            if not more_messages:
                break
            messages.extend(more_messages)
        return messages

    def _process_messages(
        self,
        client: Any,
        messages: Iterable[tuple[Any, Any]],
    ) -> int:
        message_batch = list(messages)
        ticks = []
        for _message_id, fields in message_batch:
            tick = parse_stream_fields(fields)
            if tick.product_id in self.config.product_ids:
                ticks.append(tick)

        written = self.writer.write_ticks(ticks)
        if message_batch:
            client.xack(
                self.config.stream_key,
                self.config.group_name,
                *(message_id for message_id, _fields in message_batch),
            )
        if written:
            LOGGER.debug(
                "Archived %d selected ticks from %d stream entries",
                written,
                len(message_batch),
            )
        return written

    def _recover_pending(self, client: Any) -> None:
        start_id: Any = "0-0"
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
                self._process_messages(client, messages)

            decoded_next = _decode(next_start)
            if decoded_next == "0-0" or (not messages and decoded_next == _decode(start_id)):
                break
            start_id = next_start

    def _heartbeat(self, client: Any) -> None:
        mark_heartbeat(
            client,
            self.config.heartbeat_key,
            self.config.heartbeat_ttl_seconds,
        )

    def _ensure_group(self, client: Any) -> None:
        try:
            client.xgroup_create(
                name=self.config.stream_key,
                groupname=self.config.group_name,
                id="0-0",
                mkstream=True,
            )
        except Exception as exc:
            if "busygroup" not in str(exc).lower():
                raise


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    parser = argparse.ArgumentParser(
        description="Archive selected Redis Bazaar ticks in TimescaleDB"
    )
    parser.add_argument(
        "--redis-url",
        default=os.environ.get("REDIS_URL", "redis://127.0.0.1:6379"),
    )
    parser.add_argument("--postgres-dsn", default=os.environ.get("POSTGRES_DSN"))
    parser.add_argument(
        "--products-file",
        default=os.environ.get("PRODUCTS_PATH", str(DEFAULT_PRODUCTS_PATH)),
    )
    parser.add_argument("--stream-key", default=os.environ.get("BAZAAR_STREAM", STREAM_KEY))
    parser.add_argument(
        "--group-name",
        default=os.environ.get("RAW_ARCHIVE_GROUP", DEFAULT_GROUP),
    )
    parser.add_argument(
        "--consumer-name",
        default=os.environ.get("RAW_ARCHIVE_CONSUMER", socket.gethostname()),
    )
    parser.add_argument(
        "--table-name",
        default=os.environ.get("RAW_TICK_TABLE", DEFAULT_RAW_TICK_TABLE),
    )
    parser.add_argument(
        "--heartbeat-key",
        default=os.environ.get("RAW_ARCHIVE_HEARTBEAT_KEY", DEFAULT_HEARTBEAT_KEY),
    )
    args = parser.parse_args()

    if not args.postgres_dsn:
        raise SystemExit("--postgres-dsn or POSTGRES_DSN is required")

    config = RawArchiverConfig(
        redis_url=args.redis_url,
        postgres_dsn=args.postgres_dsn,
        product_ids=load_product_ids(args.products_file),
        stream_key=args.stream_key,
        group_name=args.group_name,
        consumer_name=args.consumer_name,
        heartbeat_key=args.heartbeat_key,
    )
    archiver = RedisRawTickArchiver(
        config,
        TimescaleFeatureWriter(
            args.postgres_dsn,
            raw_table_name=args.table_name,
        ),
    )
    try:
        archiver.run_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
