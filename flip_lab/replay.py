"""Python boundary for the shared Rust policy and execution engine."""

import json
import os
from pathlib import Path
import subprocess

from .v1 import replay_v1
from .market import FIXTURE, load_archive, read_json

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY = {
    "quantity": 1000,
    "entry_delay_ms": 5 * 60_000,
    "horizon_ms": 60 * 60_000,
    "max_quote_age_ms": 120_000,
    "max_gap_ms": 90_000,
    "close_grace_ms": 180_000,
    "price_step_millis": 100,
    "sell_tax_bps": 125,
    "assumed_trade_share_bps": 5000,
}


def golden_request() -> dict:
    return read_json(FIXTURE)


def binary_path() -> Path:
    configured = os.environ.get("FLIP_REPLAY_BIN")
    if configured:
        return Path(configured)
    normal = ROOT / "ingest" / "target" / "debug" / "flip-replay"
    nearby = ROOT.parent / "skyblock-rust-target" / "debug" / "flip-replay"
    return normal if normal.is_file() else nearby if nearby.is_file() else normal


def execute(request: dict) -> dict:
    path = binary_path()
    if not path.is_file():
        raise RuntimeError("Build the replay engine with cargo build --manifest-path ingest/Cargo.toml --bin flip-replay")
    try:
        process = subprocess.run(
            [str(path.resolve())], input=json.dumps(request), capture_output=True,
            text=True, timeout=20, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("replay exceeded the local request timeout") from exc
    if process.returncode:
        raise ValueError(process.stderr.strip() or "Rust replay failed")
    report = json.loads(process.stdout)
    report["scenarios"].insert(0, replay_v1(request))
    return report


def archive_request(
    paths: list[Path],
    product_id: str,
    decision_at_ms: int | None = None,
    **overrides: int,
) -> tuple[dict, dict]:
    books, coverage = load_archive(paths, product_id)
    if not books:
        raise ValueError(f"No usable archived order books for {product_id}")
    policy = {
        **DEFAULT_POLICY,
        "decision_at_ms": books[0]["available_at_ms"] if decision_at_ms is None else decision_at_ms,
        **overrides,
    }
    return {"product_id": product_id, "books": books, "policy": policy}, coverage
