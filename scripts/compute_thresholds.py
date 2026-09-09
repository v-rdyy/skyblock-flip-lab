#!/usr/bin/env python3
"""Fit final per-item flat bands from the training era only."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from modeling.data import CsvFeatureSource, chronological_split, fit_flat_band_pct


DEFAULT_TICKS_DIR = ROOT / "data" / "ticks"
DEFAULT_PRODUCTS_PATH = ROOT / "data" / "products.json"
DEFAULT_OUTPUT_PATH = ROOT / "data" / "thresholds.json"


def load_products(path: str | Path) -> list[str]:
    with open(path) as handle:
        payload = json.load(handle)
    if not isinstance(payload, list) or not all(
        isinstance(product_id, str) and product_id for product_id in payload
    ):
        raise ValueError("products file must contain a JSON array of product ids")
    if len(payload) != len(set(payload)):
        raise ValueError("products file contains duplicate ids")
    return payload


def compute_thresholds(
    ticks_dir: str | Path,
    products: list[str],
    train_fraction: float = 0.60,
    validation_fraction: float = 0.20,
    purge_ticks: int = 5,
    quantile: float = 0.50,
    max_gap_ms: int | None = 60_000,
) -> dict[str, float]:
    source = CsvFeatureSource(ticks_dir, max_gap_ms=max_gap_ms)
    thresholds: dict[str, float] = {}
    for product_id in products:
        rows = source.rows_for(product_id)
        split = chronological_split(
            rows,
            train_fraction=train_fraction,
            validation_fraction=validation_fraction,
            purge_ticks=purge_ticks,
        )
        thresholds[product_id] = fit_flat_band_pct(
            split.train,
            quantile=quantile,
            max_gap_ms=max_gap_ms,
        )
    return thresholds


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Fit per-item flat bands without using validation or test history"
    )
    parser.add_argument("--ticks-dir", default=str(DEFAULT_TICKS_DIR))
    parser.add_argument("--products-file", default=str(DEFAULT_PRODUCTS_PATH))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT_PATH))
    parser.add_argument("--train-fraction", type=float, default=0.60)
    parser.add_argument("--validation-fraction", type=float, default=0.20)
    parser.add_argument("--purge-ticks", type=int, default=5)
    parser.add_argument("--quantile", type=float, default=0.50)
    parser.add_argument("--gap-threshold", type=int, default=60)
    args = parser.parse_args()

    if args.gap_threshold < 0:
        parser.error("--gap-threshold must be non-negative")
    max_gap_ms = None if args.gap_threshold == 0 else args.gap_threshold * 1_000

    thresholds = compute_thresholds(
        args.ticks_dir,
        load_products(args.products_file),
        train_fraction=args.train_fraction,
        validation_fraction=args.validation_fraction,
        purge_ticks=args.purge_ticks,
        quantile=args.quantile,
        max_gap_ms=max_gap_ms,
    )

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w") as handle:
        json.dump(thresholds, handle, indent=2, sort_keys=True)
        handle.write("\n")

    print(f"Wrote {len(thresholds)} training-only thresholds to {output_path}")
    for product_id, threshold in sorted(thresholds.items()):
        print(f"  {product_id:<32} {threshold:.8%}")


if __name__ == "__main__":
    main()
