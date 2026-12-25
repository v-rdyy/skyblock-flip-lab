from pathlib import Path

from flip_lab.market import normalize, load_archive


def envelope(source_at_ms, receipt_at_ms):
    return {
        "source": "hypixel_bazaar_v2",
        "received_at_ms": receipt_at_ms,
        "payload": {
            "lastUpdated": source_at_ms,
            "products": {
                "TEST_ITEM": {
                    "sell_summary": [
                        {"pricePerUnit": 4.2, "amount": 7},
                        {"pricePerUnit": 4.1, "amount": 2},
                        {"pricePerUnit": 4.2, "amount": 1},
                    ],
                    "buy_summary": [
                        {"pricePerUnit": 4.9, "amount": 5},
                        {"pricePerUnit": 4.8, "amount": 6},
                    ],
                },
            },
        },
    }


def test_maps_transaction_sides_to_book_sides_and_groups_prices():
    book = normalize(envelope(100, 101), "TEST_ITEM")
    assert book["bids"][0] == {"price_millis": 4200, "quantity": 8}
    assert book["asks"][0] == {"price_millis": 4800, "quantity": 6}
    assert book["available_at_ms"] == 101


def test_late_arrival_does_not_rewrite_the_available_book(tmp_path: Path):
    import json

    paths = []
    for i, (source, available) in enumerate([(200, 201), (100, 220), (300, 350), (200, 207)]):
        path = tmp_path / f"{i}.json"
        path.write_text(json.dumps(envelope(source, available)))
        paths.append(path)
    books, counts = load_archive(paths, "TEST_ITEM")
    assert [book["source_at_ms"] for book in books] == [200, 300]
    assert [book["available_at_ms"] for book in books] == [201, 350]
    assert counts["duplicate_or_late_books"] == 2


def test_mixed_archives_are_discovered_and_read(tmp_path):
    import gzip
    import json
    from flip_lab.market import archive_paths

    (tmp_path / "100.json").write_text(json.dumps(envelope(100, 101)))
    with gzip.open(tmp_path / "200.json.gz", "wt") as out:
        json.dump(envelope(200, 210), out)
    (tmp_path / ".x.part").touch()
    books, counts = load_archive(archive_paths(tmp_path), "TEST_ITEM")
    assert counts["files"] == 2
    assert [book["available_at_ms"] for book in books] == [101, 210]
