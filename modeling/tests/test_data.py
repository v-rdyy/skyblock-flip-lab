import math
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from modeling.data import (
    chronological_split,
    fit_flat_band_pct,
    relabel_rows,
    rows_to_matrix,
)


def make_rows(count=100, product_id="ITEM_A"):
    labels = ("down", "flat", "up")
    return [
        {
            "product_id": product_id,
            "timestamp": 1_700_000_000_000 + idx * 20_000,
            "mid_price": 100.0 + idx,
            "spread": 1.0,
            "spread_pct": 0.01,
            "momentum_5t": None if idx < 5 else 0.001,
            "momentum_20t": None if idx < 20 else 0.002,
            "volatility_20t": None if idx < 20 else 0.003,
            "volume_imbalance": 0.1,
            "label_direction_5t": labels[idx % 3],
        }
        for idx in range(count)
    ]


def test_chronological_split_purges_label_horizons():
    split = chronological_split(make_rows())

    assert len(split.train) == 55
    assert len(split.purged_train_validation) == 5
    assert len(split.validation) == 15
    assert len(split.purged_validation_test) == 5
    assert len(split.test) == 20
    assert split.train[-1]["timestamp"] < split.validation[0]["timestamp"]
    assert split.validation[-1]["timestamp"] < split.test[0]["timestamp"]


def test_chronological_split_sorts_but_never_shuffles():
    rows = list(reversed(make_rows()))

    split = chronological_split(rows)

    assert [row["timestamp"] for row in split.train] == sorted(
        row["timestamp"] for row in split.train
    )


def test_chronological_split_rejects_duplicate_timestamps():
    rows = make_rows()
    rows.append(dict(rows[-1]))

    with pytest.raises(ValueError, match="unique timestamps"):
        chronological_split(rows)


def test_chronological_split_rejects_mixed_products():
    rows = make_rows()
    rows[-1]["product_id"] = "ITEM_B"

    with pytest.raises(ValueError, match="exactly one product"):
        chronological_split(rows)


def test_rows_to_matrix_maps_missing_values_and_labels():
    matrix, labels = rows_to_matrix(make_rows(count=3))

    assert math.isnan(matrix[0][3])
    assert labels == [0, 1, 2]


def test_flat_band_is_fit_from_supplied_training_rows_only():
    rows = make_rows(count=20)
    for idx, row in enumerate(rows):
        row["mid_price"] = 100.0 if idx < 10 else 100.0 + idx

    training_threshold = fit_flat_band_pct(rows[:10], quantile=0.5, max_gap_ms=None)
    full_threshold = fit_flat_band_pct(rows, quantile=0.5, max_gap_ms=None)

    assert training_threshold == 0.0
    assert full_threshold > training_threshold


def test_relabel_rows_never_reads_past_supplied_split():
    rows = make_rows(count=20)

    labeled = relabel_rows(rows, flat_band_pct=0.001, max_gap_ms=None)

    assert len(labeled) == 15
    assert labeled[-1]["timestamp"] == rows[14]["timestamp"]
