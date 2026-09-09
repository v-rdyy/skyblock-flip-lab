import csv

import pytest

from scripts.export_timescale_ticks import validate_table_name, write_product_csv


def test_write_product_csv_preserves_contract_and_counts_gaps(tmp_path):
    rows = [
        ("ITEM_A", 101.0, 100.0, 1_000, 900, 50, 45, 1_700_000_000_000),
        ("ITEM_A", 102.0, 101.0, 1_001, 901, 51, 46, 1_700_000_020_000),
        ("ITEM_A", 103.0, 102.0, 1_002, 902, 52, 47, 1_700_000_060_001),
    ]

    stats = write_product_csv(tmp_path, "ITEM_A", rows)

    with (tmp_path / "ITEM_A.csv").open(newline="") as handle:
        exported = list(csv.DictReader(handle))
    assert [row["product_id"] for row in exported] == ["ITEM_A"] * 3
    assert [int(row["timestamp"]) for row in exported] == [row[7] for row in rows]
    assert stats.rows == 3
    assert stats.first_timestamp == rows[0][7]
    assert stats.last_timestamp == rows[-1][7]
    assert stats.gaps == 1


def test_validate_table_name_rejects_sql_fragments():
    assert validate_table_name("bazaar_ticks") == "bazaar_ticks"
    with pytest.raises(ValueError, match="Invalid SQL table"):
        validate_table_name("bazaar_ticks; DROP TABLE bazaar_ticks")
