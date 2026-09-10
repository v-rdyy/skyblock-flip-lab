"""Shared liveness helpers for supervised Python collection services."""

from __future__ import annotations

import argparse
import os
import time
from typing import Any


def mark_heartbeat(client: Any, key: str, ttl_seconds: int) -> None:
    if ttl_seconds <= 0:
        raise ValueError("heartbeat TTL must be positive")
    client.set(key, str(time.time_ns()), ex=ttl_seconds)


def check_dependencies(
    redis_url: str,
    heartbeat_key: str,
    postgres_dsn: str | None = None,
) -> None:
    """Raise when the worker heartbeat or either requested dependency is down."""
    import redis

    client = redis.Redis.from_url(redis_url)
    if not client.ping():
        raise RuntimeError("Redis ping failed")
    if client.get(heartbeat_key) is None or client.ttl(heartbeat_key) <= 0:
        raise RuntimeError(f"Missing or stale worker heartbeat: {heartbeat_key}")

    if postgres_dsn:
        import psycopg

        with psycopg.connect(postgres_dsn, connect_timeout=5) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                if cursor.fetchone() != (1,):
                    raise RuntimeError("TimescaleDB health query failed")


def main() -> None:
    parser = argparse.ArgumentParser(description="Check a supervised worker heartbeat")
    parser.add_argument(
        "--redis-url",
        default=os.environ.get("REDIS_URL", "redis://127.0.0.1:6379"),
    )
    parser.add_argument("--heartbeat-key", required=True)
    parser.add_argument("--postgres-dsn", default=os.environ.get("POSTGRES_DSN"))
    args = parser.parse_args()

    try:
        check_dependencies(args.redis_url, args.heartbeat_key, args.postgres_dsn)
    except Exception as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
