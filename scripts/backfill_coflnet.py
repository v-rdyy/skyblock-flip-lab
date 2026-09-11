"""Import and validate fixed-cadence Coflnet Bazaar history."""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
from bisect import bisect_left
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from features.compute import RawTick


COFLNET_HISTORY_URL = "https://sky.coflnet.com/api/bazaar/{product_id}/history"
COFLNET_DOCS_URL = "https://sky.coflnet.com/wiki/api"
DATA_SOURCE = "coflnet"
DEFAULT_SOURCE_MANIFEST = Path("data/data_sources.json")
DEFAULT_CACHE_DIR = Path("data/coflnet-cache")
DEFAULT_REPORT_PATH = Path("artifacts/backfill/coflnet_quality.json")
DEFAULT_CHUNK_DAYS = 7
DEFAULT_INTERVAL_MS = 2 * 60 * 60 * 1_000
DEFAULT_OVERLAP_HOURS = 24


@dataclass(frozen=True)
class CoflnetTick:
    tick: RawTick
    timestamp_was_naive: bool


@dataclass(frozen=True)
class ImportResult:
    attempted: int
    inserted: int


class CoflnetClient:
    def __init__(
        self,
        cache_dir: str | Path = DEFAULT_CACHE_DIR,
        request_interval_seconds: float = 0.7,
        timeout_seconds: float = 60.0,
        max_retries: int = 4,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if request_interval_seconds < 0:
            raise ValueError("request_interval_seconds must be non-negative")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        self.cache_dir = Path(cache_dir)
        self.request_interval_seconds = request_interval_seconds
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.sleep = sleep
        self._last_request_at: float | None = None

    def history(
        self,
        product_id: str,
        start_ms: int,
        end_ms: int,
    ) -> list[Mapping[str, Any]]:
        if start_ms >= end_ms:
            raise ValueError("history start must be before end")
        cache_path = self._cache_path(product_id, start_ms, end_ms)
        if cache_path.exists():
            with cache_path.open() as handle:
                payload = json.load(handle)
            return _require_history_list(payload)

        query = urllib.parse.urlencode(
            {
                "start": _iso_utc(start_ms),
                "end": _iso_utc(end_ms),
            }
        )
        url = f"{COFLNET_HISTORY_URL.format(product_id=product_id)}?{query}"
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/json",
                "User-Agent": "skyblocktrader-research/1.0",
            },
        )
        payload: Any = None
        for attempt in range(self.max_retries + 1):
            self._pace_request()
            try:
                with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                    payload = json.load(response)
                break
            except urllib.error.HTTPError as exc:
                if exc.code != 429 and 500 > exc.code:
                    detail = exc.read().decode("utf-8", errors="replace")[:500]
                    raise RuntimeError(f"Coflnet returned HTTP {exc.code}: {detail}") from exc
                if attempt >= self.max_retries:
                    raise
                retry_after = exc.headers.get("Retry-After")
                delay = float(retry_after) if retry_after else 2.0**attempt
                self.sleep(max(delay, self.request_interval_seconds))
            except (TimeoutError, urllib.error.URLError):
                if attempt >= self.max_retries:
                    raise
                self.sleep(max(2.0**attempt, self.request_interval_seconds))

        history = _require_history_list(payload)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with cache_path.open("w") as handle:
            json.dump(history, handle, separators=(",", ":"))
        return history

    def _pace_request(self) -> None:
        now = time.monotonic()
        if self._last_request_at is not None:
            remaining = self.request_interval_seconds - (now - self._last_request_at)
            if remaining > 0:
                self.sleep(remaining)
        self._last_request_at = time.monotonic()

    def _cache_path(self, product_id: str, start_ms: int, end_ms: int) -> Path:
        return self.cache_dir / product_id / f"{start_ms}-{end_ms}.json"


def _require_history_list(payload: Any) -> list[Mapping[str, Any]]:
    if not isinstance(payload, list) or not all(isinstance(row, Mapping) for row in payload):
        raise ValueError("Coflnet history response must be a JSON array of objects")
    return payload


def _iso_utc(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(timestamp_ms / 1_000, tz=timezone.utc).isoformat().replace(
        "+00:00", "Z"
    )


def parse_timestamp_ms(value: Any) -> tuple[int, bool]:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Coflnet timestamp must be a non-empty ISO-8601 string")
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    parsed = datetime.fromisoformat(normalized)
    was_naive = parsed.tzinfo is None
    if was_naive:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(round(parsed.timestamp() * 1_000)), was_naive


def parse_history(
    product_id: str,
    payload: Sequence[Mapping[str, Any]],
    start_ms: int,
    end_ms: int,
) -> tuple[list[CoflnetTick], dict[str, int]]:
    parsed: list[CoflnetTick] = []
    stats = {
        "rejected_rows": 0,
        "rejected_missing_fields": 0,
        "rejected_invalid_timestamps": 0,
        "rejected_invalid_prices": 0,
        "rejected_inverted_prices": 0,
        "rejected_invalid_volumes": 0,
        "outside_range_rows": 0,
        "duplicate_timestamps": 0,
    }
    for row in payload:
        try:
            timestamp, was_naive = parse_timestamp_ms(row.get("timestamp"))
        except (TypeError, ValueError, OverflowError):
            stats["rejected_rows"] += 1
            stats["rejected_invalid_timestamps"] += 1
            continue
        try:
            buy_price = float(row["buy"])
            sell_price = float(row["sell"])
            buy_volume = int(row["buyVolume"])
            sell_volume = int(row["sellVolume"])
        except KeyError:
            stats["rejected_rows"] += 1
            stats["rejected_missing_fields"] += 1
            continue
        except (TypeError, ValueError, OverflowError):
            stats["rejected_rows"] += 1
            stats["rejected_missing_fields"] += 1
            continue
        if not start_ms <= timestamp < end_ms:
            stats["outside_range_rows"] += 1
            continue
        if not all(math.isfinite(value) and value > 0 for value in (buy_price, sell_price)):
            stats["rejected_rows"] += 1
            stats["rejected_invalid_prices"] += 1
            continue
        if buy_price < sell_price:
            stats["rejected_rows"] += 1
            stats["rejected_inverted_prices"] += 1
            continue
        if buy_volume < 0 or sell_volume < 0:
            stats["rejected_rows"] += 1
            stats["rejected_invalid_volumes"] += 1
            continue
        parsed.append(
            CoflnetTick(
                tick=RawTick(
                    product_id=product_id,
                    buy_price=buy_price,
                    sell_price=sell_price,
                    buy_volume=buy_volume,
                    sell_volume=sell_volume,
                    buy_orders=0,
                    sell_orders=0,
                    timestamp=timestamp,
                ),
                timestamp_was_naive=was_naive,
            )
        )

    parsed.sort(key=lambda value: value.tick.timestamp)
    unique: list[CoflnetTick] = []
    duplicate_timestamps = 0
    for value in parsed:
        if unique and value.tick.timestamp == unique[-1].tick.timestamp:
            stats["duplicate_timestamps"] += 1
            continue
        unique.append(value)
    return unique, stats


def fetch_range(
    client: CoflnetClient,
    product_id: str,
    start_ms: int,
    end_ms: int,
    chunk_days: int = DEFAULT_CHUNK_DAYS,
) -> tuple[list[CoflnetTick], dict[str, int]]:
    if chunk_days <= 0:
        raise ValueError("chunk_days must be positive")
    chunk_ms = chunk_days * 24 * 60 * 60 * 1_000
    combined: list[CoflnetTick] = []
    totals = {
        "api_rows": 0,
        "rejected_rows": 0,
        "rejected_missing_fields": 0,
        "rejected_invalid_timestamps": 0,
        "rejected_invalid_prices": 0,
        "rejected_inverted_prices": 0,
        "rejected_invalid_volumes": 0,
        "outside_range_rows": 0,
        "duplicate_timestamps": 0,
    }
    cursor = start_ms
    while cursor < end_ms:
        chunk_end = min(cursor + chunk_ms, end_ms)
        payload = client.history(product_id, cursor, chunk_end)
        parsed, stats = parse_history(product_id, payload, cursor, chunk_end)
        totals["api_rows"] += len(payload)
        for name, value in stats.items():
            totals[name] += value
        combined.extend(parsed)
        cursor = chunk_end

    combined.sort(key=lambda value: value.tick.timestamp)
    unique: list[CoflnetTick] = []
    for value in combined:
        if unique and value.tick.timestamp == unique[-1].tick.timestamp:
            totals["duplicate_timestamps"] += 1
            continue
        unique.append(value)
    return unique, totals


def summarize_timestamps(
    rows: Sequence[CoflnetTick],
    expected_interval_ms: int = DEFAULT_INTERVAL_MS,
) -> dict[str, Any]:
    if expected_interval_ms <= 0:
        raise ValueError("expected_interval_ms must be positive")
    timestamps = [row.tick.timestamp for row in rows]
    gaps = [right - left for left, right in zip(timestamps, timestamps[1:])]
    excessive = [gap for gap in gaps if gap > int(expected_interval_ms * 1.5)]
    return {
        "rows": len(rows),
        "first_timestamp_ms": timestamps[0] if timestamps else None,
        "last_timestamp_ms": timestamps[-1] if timestamps else None,
        "naive_utc_timestamps": sum(row.timestamp_was_naive for row in rows),
        "non_increasing_timestamps": sum(gap <= 0 for gap in gaps),
        "median_interval_ms": statistics.median(gaps) if gaps else None,
        "gap_count": len(excessive),
        "largest_gap_ms": max(excessive, default=0),
    }


def write_backfill_ticks(
    postgres_dsn: str,
    rows: Iterable[CoflnetTick],
    table_name: str = "bazaar_ticks",
    source_interval_ms: int = DEFAULT_INTERVAL_MS,
) -> ImportResult:
    import re

    import psycopg
    from psycopg import sql

    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table_name):
        raise ValueError(f"invalid SQL table name: {table_name!r}")
    batch = list(rows)
    query = sql.SQL(
        "INSERT INTO {} ("
        "product_id, timestamp, buy_price, sell_price, buy_volume, sell_volume, "
        "buy_orders, sell_orders, data_source, source_interval_ms, order_counts_observed"
        ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (product_id, timestamp) DO NOTHING"
    ).format(sql.Identifier(table_name))
    values = [
        (
            row.tick.product_id,
            row.tick.timestamp,
            row.tick.buy_price,
            row.tick.sell_price,
            row.tick.buy_volume,
            row.tick.sell_volume,
            row.tick.buy_orders,
            row.tick.sell_orders,
            DATA_SOURCE,
            source_interval_ms,
            False,
        )
        for row in batch
    ]
    inserted = 0
    with psycopg.connect(postgres_dsn) as connection:
        with connection.cursor() as cursor:
            for value in values:
                cursor.execute(query, value)
                inserted += max(cursor.rowcount, 0)
        connection.commit()
    return ImportResult(attempted=len(values), inserted=inserted)


def load_live_ticks(
    postgres_dsn: str,
    product_id: str,
    start_ms: int,
    end_ms: int,
    table_name: str = "bazaar_ticks",
) -> list[RawTick]:
    import re

    import psycopg
    from psycopg import sql

    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table_name):
        raise ValueError(f"invalid SQL table name: {table_name!r}")
    query = sql.SQL(
        "SELECT product_id, buy_price, sell_price, buy_volume, sell_volume, "
        "buy_orders, sell_orders, timestamp FROM {} "
        "WHERE product_id = %s AND timestamp >= %s AND timestamp < %s "
        "AND data_source = 'hypixel_live' ORDER BY timestamp"
    ).format(sql.Identifier(table_name))
    with psycopg.connect(postgres_dsn) as connection:
        with connection.cursor() as cursor:
            cursor.execute(query, (product_id, start_ms, end_ms))
            return [RawTick(*row) for row in cursor.fetchall()]


def compare_overlap(
    coflnet_rows: Sequence[CoflnetTick],
    live_rows: Sequence[RawTick],
    tolerance_ms: int = 5 * 60 * 1_000,
) -> dict[str, Any]:
    live_timestamps = [row.timestamp for row in live_rows]
    price_errors: list[float] = []
    volume_errors: list[float] = []
    time_offsets: list[int] = []
    for source_row in coflnet_rows:
        source = source_row.tick
        position = bisect_left(live_timestamps, source.timestamp)
        candidates = [
            live_rows[index]
            for index in (position - 1, position)
            if 0 <= index < len(live_rows)
        ]
        if not candidates:
            continue
        nearest = min(candidates, key=lambda row: abs(row.timestamp - source.timestamp))
        offset = abs(nearest.timestamp - source.timestamp)
        if offset > tolerance_ms:
            continue
        time_offsets.append(offset)
        for source_value, live_value in (
            (source.buy_price, nearest.buy_price),
            (source.sell_price, nearest.sell_price),
        ):
            price_errors.append(abs(source_value - live_value) / live_value)
        for source_value, live_value in (
            (source.buy_volume, nearest.buy_volume),
            (source.sell_volume, nearest.sell_volume),
        ):
            denominator = max(abs(live_value), 1)
            volume_errors.append(abs(source_value - live_value) / denominator)

    return {
        "coflnet_rows": len(coflnet_rows),
        "live_rows": len(live_rows),
        "matched_rows": len(time_offsets),
        "median_time_offset_ms": statistics.median(time_offsets) if time_offsets else None,
        "max_time_offset_ms": max(time_offsets, default=None),
        "median_price_relative_error": (
            statistics.median(price_errors) if price_errors else None
        ),
        "max_price_relative_error": max(price_errors, default=None),
        "median_volume_relative_error": (
            statistics.median(volume_errors) if volume_errors else None
        ),
        "max_volume_relative_error": max(volume_errors, default=None),
    }


def load_products(path: str | Path) -> list[str]:
    with open(path) as handle:
        payload = json.load(handle)
    if not isinstance(payload, list) or not all(isinstance(value, str) and value for value in payload):
        raise ValueError("products file must contain a JSON array of product IDs")
    return payload


def load_source_manifest(path: str | Path) -> dict[str, Any]:
    with open(path) as handle:
        payload = json.load(handle)
    required = ("cutover_timestamp_ms", "evaluation_cadence_ms", "historical")
    if not isinstance(payload, dict) or any(name not in payload for name in required):
        raise ValueError("source manifest is missing required fields")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres-dsn", default=os.environ.get("POSTGRES_DSN"))
    parser.add_argument("--products-file", default="data/products.json")
    parser.add_argument("--source-manifest", default=str(DEFAULT_SOURCE_MANIFEST))
    parser.add_argument("--cache-dir", default=str(DEFAULT_CACHE_DIR))
    parser.add_argument("--report-path", default=str(DEFAULT_REPORT_PATH))
    parser.add_argument("--raw-table-name", default=os.environ.get("RAW_TICK_TABLE", "bazaar_ticks"))
    parser.add_argument("--chunk-days", type=int, default=DEFAULT_CHUNK_DAYS)
    parser.add_argument("--overlap-hours", type=int, default=DEFAULT_OVERLAP_HOURS)
    parser.add_argument("--request-interval-seconds", type=float, default=0.7)
    args = parser.parse_args()

    if not args.postgres_dsn:
        raise SystemExit("--postgres-dsn or POSTGRES_DSN is required")
    if args.overlap_hours < 0:
        raise SystemExit("--overlap-hours must be non-negative")

    manifest = load_source_manifest(args.source_manifest)
    historical = manifest["historical"]
    start_ms = int(historical["start_inclusive_ms"])
    cutover_ms = int(manifest["cutover_timestamp_ms"])
    interval_ms = int(manifest["evaluation_cadence_ms"])
    overlap_end_ms = min(
        cutover_ms + args.overlap_hours * 60 * 60 * 1_000,
        int(time.time() * 1_000),
    )
    products = load_products(args.products_file)
    client = CoflnetClient(
        cache_dir=args.cache_dir,
        request_interval_seconds=args.request_interval_seconds,
    )

    report: dict[str, Any] = {
        "source": DATA_SOURCE,
        "source_docs": COFLNET_DOCS_URL,
        "source_endpoint": COFLNET_HISTORY_URL,
        "start_inclusive_ms": start_ms,
        "cutover_exclusive_ms": cutover_ms,
        "expected_interval_ms": interval_ms,
        "known_limitations": [
            "The public history endpoint supplies aggregate history, not native 20-second ticks.",
            "The public history endpoint omits buy/sell order counts; imported zeros are marked unobserved.",
            "Coflnet timestamps omit an explicit timezone and are interpreted as UTC per the API examples.",
        ],
        "products": {},
    }
    all_backfill_rows: list[CoflnetTick] = []
    for index, product_id in enumerate(products, start=1):
        print(f"[{index}/{len(products)}] fetching {product_id}", flush=True)
        rows, fetch_stats = fetch_range(
            client,
            product_id,
            start_ms,
            cutover_ms,
            chunk_days=args.chunk_days,
        )
        all_backfill_rows.extend(rows)
        product_report: dict[str, Any] = {
            **fetch_stats,
            **summarize_timestamps(rows, interval_ms),
        }
        if overlap_end_ms > cutover_ms:
            overlap_rows, overlap_fetch_stats = fetch_range(
                client,
                product_id,
                cutover_ms,
                overlap_end_ms,
                chunk_days=args.chunk_days,
            )
            live_rows = load_live_ticks(
                args.postgres_dsn,
                product_id,
                cutover_ms,
                overlap_end_ms,
                args.raw_table_name,
            )
            product_report["overlap_fetch"] = overlap_fetch_stats
            product_report["overlap"] = compare_overlap(overlap_rows, live_rows)
        report["products"][product_id] = product_report

    result = write_backfill_ticks(
        args.postgres_dsn,
        all_backfill_rows,
        table_name=args.raw_table_name,
        source_interval_ms=interval_ms,
    )
    report["import"] = asdict(result)
    report["summary"] = {
        "products": len(products),
        "rows": len(all_backfill_rows),
        "rejected_rows": sum(
            value["rejected_rows"] for value in report["products"].values()
        ),
        "naive_utc_timestamps": sum(
            value["naive_utc_timestamps"] for value in report["products"].values()
        ),
        "gap_count": sum(value["gap_count"] for value in report["products"].values()),
        "largest_gap_ms": max(
            (value["largest_gap_ms"] for value in report["products"].values()),
            default=0,
        ),
        "overlap_matches": sum(
            value.get("overlap", {}).get("matched_rows", 0)
            for value in report["products"].values()
        ),
        "overlap_source_rows": sum(
            value.get("overlap", {}).get("coflnet_rows", 0)
            for value in report["products"].values()
        ),
        "overlap_products_over_1pct_median_price_error": sorted(
            product_id
            for product_id, value in report["products"].items()
            if (value.get("overlap", {}).get("median_price_relative_error") or 0.0)
            > 0.01
        ),
    }
    report_path = Path(args.report_path)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open("w") as handle:
        json.dump(report, handle, indent=2, sort_keys=True)
        handle.write("\n")
    print(
        f"Imported {result.inserted:,}/{result.attempted:,} Coflnet rows; "
        f"quality report: {report_path}"
    )


if __name__ == "__main__":
    main()
