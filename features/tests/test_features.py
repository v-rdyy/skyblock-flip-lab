"""
Tests for Stage 4 feature computation (features/compute.py).

Covers:
  - No-lookahead test (SPEC §9): perturbing future ticks must not change
    any backward-only feature value at a given index.
  - Individual feature function correctness against synthetic data.
  - Edge cases: insufficient history → None, zero volume, zero mid_price.

Run with: pytest features/tests/test_features.py -v
"""

import math
import pytest
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from features.compute import (
    BACKWARD_ONLY_FEATURES,
    RawTick,
    compute_feature_row,
    compute_mid_price,
    compute_momentum,
    compute_spread,
    compute_spread_pct,
    compute_volatility,
    compute_volume_imbalance,
    label_direction_5t,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_tick(
    buy_price: float,
    sell_price: float,
    buy_volume: int = 1_000_000,
    sell_volume: int = 800_000,
    buy_orders: int = 50,
    sell_orders: int = 40,
    idx: int = 0,
    product_id: str = "ENCHANTED_IRON",
) -> RawTick:
    return RawTick(
        product_id=product_id,
        buy_price=buy_price,
        sell_price=sell_price,
        buy_volume=buy_volume,
        sell_volume=sell_volume,
        buy_orders=buy_orders,
        sell_orders=sell_orders,
        timestamp=1_700_000_000_000 + idx * 20_000,
    )


def make_series(
    buy_prices: list[float],
    sell_prices: list[float] | None = None,
    product_id: str = "ENCHANTED_IRON",
) -> list[RawTick]:
    """Build a tick series. sell_prices defaults to 0.95 * buy_prices if omitted."""
    if sell_prices is None:
        sell_prices = [p * 0.95 for p in buy_prices]
    return [
        make_tick(bp, sp, idx=i, product_id=product_id)
        for i, (bp, sp) in enumerate(zip(buy_prices, sell_prices))
    ]


# ---------------------------------------------------------------------------
# No-lookahead test (SPEC §9)
# ---------------------------------------------------------------------------

class TestNoLookahead:
    """
    SPEC §9 requirement: perturbing/masking ticks after a given index must
    not change any backward-only feature value computed at that index.

    This is a real automated assertion, not a visual/manual check.
    """

    def _build_base_series(self) -> list[RawTick]:
        # 30 ticks with a mild upward trend + some noise, realistic Skyblock prices.
        buy_prices = [
            573.0 + i * 0.3 + (1.5 if i % 3 == 0 else 0.0)
            for i in range(30)
        ]
        return make_series(buy_prices)

    def _perturb_future(
        self,
        ticks: list[RawTick],
        idx: int,
    ) -> list[RawTick]:
        """Replace all ticks after idx with extreme sentinel values."""
        sentinel = RawTick(
            product_id="__PERTURBED__",
            buy_price=999_999.0,
            sell_price=0.001,
            buy_volume=0,
            sell_volume=999_999_999,
            buy_orders=0,
            sell_orders=0,
            timestamp=0,
        )
        return list(ticks[: idx + 1]) + [sentinel] * (len(ticks) - idx - 1)

    def test_backward_features_unchanged_after_future_perturbation(self):
        """
        Core SPEC §9 no-lookahead test.

        Compute all backward-only features at idx=25 with the original tick
        series, then replace ticks[26:] with extreme sentinel values and
        recompute. Every backward-only feature must be bit-identical.
        """
        ticks = self._build_base_series()
        idx = 25  # well past the 20-tick minimum for windowed features

        row_base = compute_feature_row(ticks, idx, flat_band_pct=0.005)
        row_perturbed = compute_feature_row(
            self._perturb_future(ticks, idx), idx, flat_band_pct=0.005
        )

        for col in BACKWARD_ONLY_FEATURES:
            assert row_base[col] == row_perturbed[col], (
                f"Feature '{col}' changed after future-tick perturbation — lookahead bug!"
            )

    def test_label_can_change_after_future_perturbation(self):
        """
        Confirms the test is sensitive: label_direction_5t DOES change when
        future ticks change (proving the perturbation actually affected future data).
        """
        ticks = self._build_base_series()
        idx = 20

        row_base = compute_feature_row(ticks, idx, flat_band_pct=0.005)
        row_perturbed = compute_feature_row(
            self._perturb_future(ticks, idx), idx, flat_band_pct=0.005
        )

        # label_direction_5t uses ticks[idx+5], which is perturbed → must differ
        # (sentinel buy_price=999999 vs base ~580 → direction will flip)
        assert row_base["label_direction_5t"] != row_perturbed["label_direction_5t"], (
            "label_direction_5t did not change after perturbing future ticks — "
            "the perturbation may not be reaching the forward window"
        )

    def test_no_lookahead_holds_at_minimum_window_boundary(self):
        """
        At idx=20 (the exact minimum for volatility_20t / momentum_20t),
        features are still unaffected by future perturbation.
        """
        ticks = self._build_base_series()
        idx = 20

        row_base = compute_feature_row(ticks, idx, flat_band_pct=0.005)
        row_perturbed = compute_feature_row(
            self._perturb_future(ticks, idx), idx, flat_band_pct=0.005
        )

        for col in BACKWARD_ONLY_FEATURES:
            assert row_base[col] == row_perturbed[col], (
                f"Feature '{col}' changed at window boundary idx=20 — lookahead bug!"
            )

    def test_individual_compute_momentum_no_lookahead(self):
        """compute_momentum reads exactly ticks[idx-window..idx], nothing beyond."""
        ticks = self._build_base_series()
        idx = 10
        window = 5

        result_base = compute_momentum(ticks, idx, window)
        perturbed = self._perturb_future(ticks, idx)
        result_perturbed = compute_momentum(perturbed, idx, window)

        assert result_base == result_perturbed

    def test_individual_compute_volatility_no_lookahead(self):
        """compute_volatility reads exactly ticks[idx-20..idx], nothing beyond."""
        ticks = self._build_base_series()
        idx = 25

        result_base = compute_volatility(ticks, idx)
        perturbed = self._perturb_future(ticks, idx)
        result_perturbed = compute_volatility(perturbed, idx)

        assert result_base == result_perturbed


# ---------------------------------------------------------------------------
# Point-in-time feature correctness
# ---------------------------------------------------------------------------

class TestMidPrice:
    def test_basic(self):
        tick = make_tick(buy_price=600.0, sell_price=570.0)
        assert compute_mid_price(tick) == pytest.approx(585.0)

    def test_equal_prices(self):
        tick = make_tick(buy_price=100.0, sell_price=100.0)
        assert compute_mid_price(tick) == pytest.approx(100.0)


class TestSpread:
    def test_positive_spread(self):
        tick = make_tick(buy_price=600.0, sell_price=570.0)
        assert compute_spread(tick) == pytest.approx(30.0)

    def test_spread_pct(self):
        tick = make_tick(buy_price=600.0, sell_price=570.0)
        mid = 585.0
        assert compute_spread_pct(tick) == pytest.approx(30.0 / mid)

    def test_tight_spread(self):
        tick = make_tick(buy_price=100.0, sell_price=99.0)
        assert compute_spread(tick) == pytest.approx(1.0)
        assert compute_spread_pct(tick) == pytest.approx(1.0 / 99.5)


class TestVolumeImbalance:
    def test_buy_heavy(self):
        tick = make_tick(600.0, 570.0, buy_volume=3_000_000, sell_volume=1_000_000)
        result = compute_volume_imbalance(tick)
        assert result == pytest.approx((3_000_000 - 1_000_000) / 4_000_000)
        assert result > 0

    def test_sell_heavy(self):
        tick = make_tick(600.0, 570.0, buy_volume=500_000, sell_volume=2_000_000)
        result = compute_volume_imbalance(tick)
        assert result is not None and result < 0

    def test_balanced(self):
        tick = make_tick(600.0, 570.0, buy_volume=1_000_000, sell_volume=1_000_000)
        assert compute_volume_imbalance(tick) == pytest.approx(0.0)

    def test_zero_volume_returns_none(self):
        tick = make_tick(600.0, 570.0, buy_volume=0, sell_volume=0)
        assert compute_volume_imbalance(tick) is None


# ---------------------------------------------------------------------------
# Windowed feature correctness
# ---------------------------------------------------------------------------

class TestMomentum:
    def test_5t_upward(self):
        # Flat then a step up at idx 5
        prices = [100.0] * 5 + [110.0] * 5
        ticks = make_series(prices)
        mom = compute_momentum(ticks, idx=9, window=5)
        # mid at idx=9 is 110*0.975 = 107.25, mid at idx=4 is 100*0.975 = 97.5
        # but sell_price = 0.95 * buy_price, so mid = buy * 0.975
        # momentum = (110*0.975 - 100*0.975) / (100*0.975) = 10/100 = 0.1
        assert mom == pytest.approx(0.1)

    def test_5t_downward(self):
        prices = [100.0] * 5 + [90.0] * 5
        ticks = make_series(prices)
        mom = compute_momentum(ticks, idx=9, window=5)
        assert mom == pytest.approx(-0.1)

    def test_20t_insufficient_history(self):
        ticks = make_series([100.0] * 15)
        assert compute_momentum(ticks, idx=14, window=20) is None

    def test_5t_insufficient_history(self):
        ticks = make_series([100.0] * 4)
        assert compute_momentum(ticks, idx=3, window=5) is None

    def test_exactly_at_window_boundary(self):
        ticks = make_series([100.0] * 5 + [105.0])
        # idx=5, window=5 → looks back to idx=0
        mom = compute_momentum(ticks, idx=5, window=5)
        assert mom == pytest.approx(0.05)

    def test_one_tick_before_window_returns_none(self):
        ticks = make_series([100.0] * 5)
        # idx=4, window=5 → needs idx-5 = -1 → not available
        assert compute_momentum(ticks, idx=4, window=5) is None


class TestVolatility:
    def test_constant_price_is_zero_volatility(self):
        ticks = make_series([100.0] * 25)
        vol = compute_volatility(ticks, idx=24, window=20)
        assert vol == pytest.approx(0.0, abs=1e-12)

    def test_increasing_price_has_positive_volatility(self):
        ticks = make_series([100.0 + i for i in range(25)])
        vol = compute_volatility(ticks, idx=24, window=20)
        assert vol is not None and vol > 0.0

    def test_insufficient_history(self):
        ticks = make_series([100.0] * 15)
        assert compute_volatility(ticks, idx=14, window=20) is None

    def test_exactly_at_window_boundary(self):
        ticks = make_series([100.0 + i * 0.1 for i in range(21)])
        vol = compute_volatility(ticks, idx=20, window=20)
        assert vol is not None  # 21 ticks → exactly 20 returns → computable

    def test_one_tick_before_boundary(self):
        ticks = make_series([100.0] * 20)
        assert compute_volatility(ticks, idx=19, window=20) is None


# ---------------------------------------------------------------------------
# Label direction (forward-looking — correctness only, no lookahead test)
# ---------------------------------------------------------------------------

class TestLabelDirection:
    def _series_with_known_future(self) -> list[RawTick]:
        # 30 ticks: flat for 25 ticks, then a 2% jump at tick 26
        buy_prices = [100.0] * 25 + [102.0] * 5
        return make_series(buy_prices)

    def test_label_up(self):
        ticks = self._series_with_known_future()
        # at idx=20, mid[25] is ~99.35 vs mid[20] is ~97.50 → +2% → "up"
        label = label_direction_5t(ticks, idx=20, flat_band_pct=0.005)
        assert label == "up"

    def test_label_flat(self):
        ticks = make_series([100.0] * 30)
        label = label_direction_5t(ticks, idx=20, flat_band_pct=0.005)
        assert label == "flat"

    def test_label_down(self):
        buy_prices = [100.0] * 25 + [98.0] * 5
        ticks = make_series(buy_prices)
        label = label_direction_5t(ticks, idx=20, flat_band_pct=0.005)
        assert label == "down"

    def test_label_none_when_insufficient_future(self):
        # idx=27 in a 30-tick series → idx+5=32 ≥ 30 → None
        ticks = make_series([100.0] * 30)
        assert label_direction_5t(ticks, idx=27, flat_band_pct=0.005) is None

    def test_label_none_at_exact_boundary(self):
        # idx=25 in 30-tick series → idx+5=30 ≥ 30 → None (need idx+5 < len)
        ticks = make_series([100.0] * 30)
        assert label_direction_5t(ticks, idx=25, flat_band_pct=0.005) is None

    def test_label_available_one_before_boundary(self):
        # idx=24 in 30-tick series → idx+5=29 < 30 → computable
        ticks = make_series([100.0] * 30)
        assert label_direction_5t(ticks, idx=24, flat_band_pct=0.005) is not None

    def test_flat_band_threshold_controls_classification(self):
        """A wide flat band can reclassify a small move from 'up' to 'flat'."""
        buy_prices = [100.0] * 25 + [100.3] * 5  # 0.3% increase
        ticks = make_series(buy_prices)
        assert label_direction_5t(ticks, idx=20, flat_band_pct=0.001) == "up"
        assert label_direction_5t(ticks, idx=20, flat_band_pct=0.005) == "flat"


# ---------------------------------------------------------------------------
# compute_feature_row integration
# ---------------------------------------------------------------------------

class TestComputeFeatureRow:
    def test_row_has_all_expected_keys(self):
        ticks = make_series([100.0 + i * 0.5 for i in range(30)])
        row = compute_feature_row(ticks, idx=25, flat_band_pct=0.005)
        expected_keys = {
            "product_id", "timestamp",
            "mid_price", "spread", "spread_pct", "volume_imbalance",
            "momentum_5t", "momentum_20t", "volatility_20t",
            "label_direction_5t",
        }
        assert set(row.keys()) == expected_keys

    def test_early_row_has_none_for_windowed_features(self):
        ticks = make_series([100.0] * 30)
        row = compute_feature_row(ticks, idx=3, flat_band_pct=0.005)
        assert row["momentum_5t"] is None
        assert row["momentum_20t"] is None
        assert row["volatility_20t"] is None

    def test_point_features_non_none_for_all_valid_ticks(self):
        ticks = make_series([100.0] * 30)
        row = compute_feature_row(ticks, idx=0, flat_band_pct=0.005)
        assert row["mid_price"] is not None
        assert row["spread"] is not None
        assert row["spread_pct"] is not None
        assert row["volume_imbalance"] is not None

    def test_product_id_and_timestamp_match_tick(self):
        ticks = make_series([100.0] * 30, product_id="ENCHANTED_IRON")
        idx = 15
        row = compute_feature_row(ticks, idx=idx, flat_band_pct=0.005)
        assert row["product_id"] == "ENCHANTED_IRON"
        assert row["timestamp"] == ticks[idx].timestamp
