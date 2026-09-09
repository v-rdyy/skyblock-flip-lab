import csv
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from features.backfill import backfill_directory, compute_rows, load_raw_ticks
from features.compute import RawTick


def make_tick(idx: int) -> RawTick:
    return RawTick(
        product_id="ITEM_A",
        buy_price=101.0 + idx,
        sell_price=100.0 + idx,
        buy_volume=1_000 + idx,
        sell_volume=900 + idx,
        buy_orders=50,
        sell_orders=45,
        timestamp=1_700_000_000_000 + idx * 20_000,
    )


def write_ticks(path, ticks):
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=(
                "product_id",
                "buy_price",
                "sell_price",
                "buy_volume",
                "sell_volume",
                "buy_orders",
                "sell_orders",
                "timestamp",
            ),
        )
        writer.writeheader()
        for tick in ticks:
            writer.writerow(tick.__dict__)


def test_load_raw_ticks_sorts_and_deduplicates(tmp_path):
    path = tmp_path / "ITEM_A.csv"
    write_ticks(path, [make_tick(1), make_tick(0), make_tick(1)])

    loaded = load_raw_ticks(path)

    assert [tick.timestamp for tick in loaded] == [make_tick(0).timestamp, make_tick(1).timestamp]


def test_compute_rows_uses_five_tick_label_delay():
    rows = compute_rows([make_tick(idx) for idx in range(26)], flat_band_pct=0.001)

    assert len(rows) == 21
    assert rows[-1]["timestamp"] == make_tick(20).timestamp
    assert rows[-1]["momentum_20t"] is not None


class RecordingWriter:
    def __init__(self):
        self.batches = []
        self.raw_batches = []

    def write_rows(self, rows):
        batch = list(rows)
        self.batches.append(batch)
        return len(batch)

    def write_ticks(self, ticks):
        batch = list(ticks)
        self.raw_batches.append(batch)
        return len(batch)


def test_backfill_directory_batches_rows(tmp_path):
    write_ticks(tmp_path / "ITEM_A.csv", [make_tick(idx) for idx in range(16)])
    writer = RecordingWriter()

    counts = backfill_directory(
        tmp_path,
        {"ITEM_A": 0.001},
        writer,
        batch_size=4,
    )

    assert counts == {"ITEM_A": 11}
    assert [len(batch) for batch in writer.raw_batches] == [4, 4, 4, 4]
    assert [len(batch) for batch in writer.batches] == [4, 4, 3]


def test_backfill_surfaces_missing_configured_history(tmp_path):
    with pytest.raises(FileNotFoundError, match="Missing tick history"):
        backfill_directory(tmp_path, {"MISSING": 0.001}, RecordingWriter())
