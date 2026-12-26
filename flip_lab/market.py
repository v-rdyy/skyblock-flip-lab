"""Translate archived Bazaar summaries into point-in-time replay inputs."""

from __future__ import annotations

import gzip
import json
import math
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

FIXTURE = Path(__file__).parent / "fixtures" / "golden.json"


def archive_paths(directory: Path) -> list[Path]:
    return sorted([*directory.glob("*.json"), *directory.glob("*.json.gz")])


def read_json(path: Path) -> dict[str, Any]:
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8") as source:
            return json.load(source, parse_float=Decimal)
    return json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)


def price_millis(value: Any) -> int:
    converted = Decimal(str(value))
    if not converted.is_finite() or converted <= 0 or converted > 10**12:
        raise ValueError("invalid Bazaar price")
    mills = int((converted * 1000).to_integral_value(rounding=ROUND_HALF_UP))
    if mills <= 0:
        raise ValueError("Bazaar price below replay precision")
    return mills


def levels(records: list[dict], *, descending: bool) -> list[dict[str, int]]:
    merged: dict[int, int] = {}
    for record in records:
        amount = record["amount"]
        if type(amount) is not int or amount <= 0:
            raise ValueError("invalid Bazaar quantity")
        price = price_millis(record["pricePerUnit"])
        merged[price] = merged.get(price, 0) + amount
    return [
        {"price_millis": price, "quantity": merged[price]}
        for price in sorted(merged, reverse=descending)
    ]


def normalize(envelope: dict, product_id: str) -> dict | None:
    if envelope.get("source") != "hypixel_bazaar_v2":
        raise ValueError("expected an archived Hypixel v2 response")
    payload = envelope["payload"]
    product = payload["products"].get(product_id)
    if product is None:
        return None
    # Hypixel labels the summaries by which immediate transaction they satisfy:
    # sell_summary pays an instant seller (bids), buy_summary charges an instant buyer (asks).
    bids = levels(product["sell_summary"], descending=True)
    asks = levels(product["buy_summary"], descending=False)
    if not bids or not asks or bids[0]["price_millis"] >= asks[0]["price_millis"]:
        return None
    source = payload["lastUpdated"]
    received = envelope["received_at_ms"]
    if type(source) is not int or type(received) is not int or not 0 < source <= received:
        raise ValueError("invalid source/receipt timestamps")
    return {
        "source_at_ms": source,
        "available_at_ms": received,
        "bids": bids,
        "asks": asks,
    }


def replay_book(envelope: dict, product_id: str) -> dict | None:
    book = normalize(envelope, product_id)
    if book is None:
        return None
    qs = envelope["payload"]["products"][product_id].get("quick_status") or {}
    try:
        bid, ask = float(qs["sellPrice"]), float(qs["buyPrice"])
    except (KeyError, ValueError, TypeError, OverflowError):
        return book
    if 0 < bid < ask and math.isfinite(ask):
        book["quick"] = {"bid": bid, "ask": ask}
    return book


def load_archive(paths: list[Path], product_id: str) -> tuple[list[dict], dict[str, int]]:
    """Replay one product in the original order information became available."""
    candidates = []
    counts = {
        "files": len(paths),
        "missing_or_unusable_books": 0,
        "duplicate_or_late_books": 0,
    }
    for path in paths:
        try:
            book = replay_book(read_json(path), product_id)
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            raise ValueError(f"{path.name}: {exc}") from exc
        if book is None:
            counts["missing_or_unusable_books"] += 1
        else:
            candidates.append(book)

    books: list[dict] = []
    for book in sorted(candidates, key=lambda value: (value["available_at_ms"], value["source_at_ms"])):
        if books and book["source_at_ms"] <= books[-1]["source_at_ms"]:
            counts["duplicate_or_late_books"] += 1
            continue
        books.append(book)
    return books, counts
