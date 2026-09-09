"""
Stage 4 — Feature engineering (SPEC §3, Layer 3).

Every function except label_direction_5t is strictly backward-looking:
it may only access ticks[0..idx], never ticks[idx+1..].

The no-lookahead constraint is enforced by an automated test (SPEC §9).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional, Sequence


@dataclass(frozen=True)
class RawTick:
    """Layer 1 tick (SPEC §3) — mirrors the Rust ingestor's Tick struct."""
    product_id: str
    buy_price: float    # insta-buy cost (top sell-offer book)
    sell_price: float   # insta-sell proceeds (top buy-order book)
    buy_volume: int
    sell_volume: int
    buy_orders: int
    sell_orders: int
    timestamp: int      # unix ms


# All Layer 3 columns that must be backward-only.
# Used by the no-lookahead test to enumerate what to check.
BACKWARD_ONLY_FEATURES = (
    "mid_price",
    "spread",
    "spread_pct",
    "volume_imbalance",
    "momentum_5t",
    "momentum_20t",
    "volatility_20t",
)


# ---------------------------------------------------------------------------
# Point-in-time features (only need the current tick)
# ---------------------------------------------------------------------------

def compute_mid_price(tick: RawTick) -> float:
    return (tick.buy_price + tick.sell_price) / 2.0


def compute_spread(tick: RawTick) -> float:
    """buy_price - sell_price (positive for valid bazaar quotes)."""
    return tick.buy_price - tick.sell_price


def compute_spread_pct(tick: RawTick) -> float:
    """spread / mid_price."""
    mid = compute_mid_price(tick)
    return (tick.buy_price - tick.sell_price) / mid


def compute_volume_imbalance(tick: RawTick) -> Optional[float]:
    """(buy_volume - sell_volume) / (buy_volume + sell_volume). None if total is zero."""
    total = tick.buy_volume + tick.sell_volume
    if total == 0:
        return None
    return (tick.buy_volume - tick.sell_volume) / total


# ---------------------------------------------------------------------------
# Windowed features (require a history of ticks — backward-only)
# ---------------------------------------------------------------------------

def compute_momentum(
    ticks: Sequence[RawTick],
    idx: int,
    window: int,
) -> Optional[float]:
    """
    % change in mid_price over `window` ticks backward.
    Returns None if there are fewer than `window` prior ticks.
    Reads only ticks[idx-window..idx] — never forward.
    """
    if idx < window:
        return None
    past_mid = compute_mid_price(ticks[idx - window])
    if past_mid == 0.0:
        return None
    return (compute_mid_price(ticks[idx]) - past_mid) / past_mid


def max_gap_ms_in_window(ticks: Sequence[RawTick], idx: int, window: int) -> int:
    """
    Return the largest adjacent timestamp gap (ms) among ticks[idx-window .. idx].
    Caller must ensure idx >= window.
    """
    max_gap = 0
    for i in range(idx - window, idx):
        gap = ticks[i + 1].timestamp - ticks[i].timestamp
        if gap > max_gap:
            max_gap = gap
    return max_gap


def compute_volatility(
    ticks: Sequence[RawTick],
    idx: int,
    window: int = 20,
) -> Optional[float]:
    """
    Rolling stddev of mid_price percentage returns over `window` periods.

    Requires `window + 1` ticks (ticks[idx-window..idx]) to produce
    `window` returns. Returns None if insufficient history.
    Reads only backward — never forward.
    """
    if idx < window:
        return None
    mids = [compute_mid_price(ticks[i]) for i in range(idx - window, idx + 1)]
    returns = []
    for i in range(1, len(mids)):
        if mids[i - 1] == 0.0:
            return None
        returns.append(mids[i] / mids[i - 1] - 1.0)
    n = len(returns)
    if n == 0:
        return None
    mean = sum(returns) / n
    variance = sum((r - mean) ** 2 for r in returns) / (n - 1) if n > 1 else 0.0
    return math.sqrt(variance)


# ---------------------------------------------------------------------------
# Label — the ONLY forward-looking column (SPEC §3 hard rule)
# ---------------------------------------------------------------------------

def label_direction_5t(
    ticks: Sequence[RawTick],
    idx: int,
    flat_band_pct: float,
) -> Optional[str]:
    """
    Classify mid_price direction over the next 5 ticks forward.
    Returns 'up', 'down', or 'flat'. None if insufficient future ticks.

    THIS IS THE ONLY FUNCTION THAT READS FORWARD (ticks[idx+1..idx+5]).
    Must never appear in backward-only feature assertions.

    flat_band_pct has no default — must be supplied explicitly.
    Threshold is NOT finalized: tune against real data distribution once
    historical tick collection completes.
    """
    if idx + 5 >= len(ticks):
        return None
    mid_now = compute_mid_price(ticks[idx])
    mid_future = compute_mid_price(ticks[idx + 5])
    if mid_now == 0.0:
        return None
    pct_change = (mid_future - mid_now) / mid_now
    if pct_change > flat_band_pct:
        return "up"
    if pct_change < -flat_band_pct:
        return "down"
    return "flat"


# ---------------------------------------------------------------------------
# Aggregated feature row (Layer 3 output — SPEC §3)
# ---------------------------------------------------------------------------

def compute_feature_row(
    ticks: Sequence[RawTick],
    idx: int,
    flat_band_pct: float,
    max_gap_ms: Optional[int] = None,
) -> dict:
    """
    Compute all Layer 3 features for ticks[idx].

    All keys in BACKWARD_ONLY_FEATURES use only ticks[0..idx].
    label_direction_5t uses ticks[idx+1..idx+5] — the only forward read.
    None values mean insufficient history (expected for early ticks in a series).

    max_gap_ms: if set, momentum_20t and volatility_20t return None when any
    adjacent timestamp gap in their 20-tick window exceeds this value. This
    prevents silently computing window features over a distorted time range
    caused by ingestor stalls or Mac sleep. Has no effect on momentum_5t
    (short window) or point-in-time features.
    """
    tick = ticks[idx]

    # Gap check for the 20-tick window — backward-only, so no-lookahead is preserved.
    _w20_gap_exceeds = (
        max_gap_ms is not None
        and idx >= 20
        and max_gap_ms_in_window(ticks, idx, 20) > max_gap_ms
    )

    return {
        "product_id": tick.product_id,
        "timestamp": tick.timestamp,
        "mid_price": compute_mid_price(tick),
        "spread": compute_spread(tick),
        "spread_pct": compute_spread_pct(tick),
        "volume_imbalance": compute_volume_imbalance(tick),
        "momentum_5t": compute_momentum(ticks, idx, window=5),
        "momentum_20t": None if _w20_gap_exceeds else compute_momentum(ticks, idx, window=20),
        "volatility_20t": None if _w20_gap_exceeds else compute_volatility(ticks, idx, window=20),
        "label_direction_5t": label_direction_5t(ticks, idx, flat_band_pct),
    }
