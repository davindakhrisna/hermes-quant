"""Unit tests for causal indicators: DV-ZScore/VSI regime engine and KDAS AVWAP."""

from __future__ import annotations

import unittest

from engine import Bar
from indicators import (
    VSI_REGIME_EXTREME_PANIC,
    VSI_REGIME_LOW_VOL,
    VSI_REGIME_NORMAL,
    VSI_REGIME_OVERHEATED,
    anchored_vwap,
    classify_vsi_regime,
    compute_dv_zscore,
    kaufman_er,
    latest_swing_anchor_ts,
)


def _bars(count: int = 160, base: float = 90_000.0, step: float = 50.0) -> list[Bar]:
    out: list[Bar] = []
    price = base
    for i in range(count):
        delta = step if i % 3 != 0 else -step * 0.4
        o = price
        c = o + delta
        out.append(
            Bar(
                ts=1700000000 + i * 900,
                open=o,
                high=max(o, c) + 40.0,
                low=min(o, c) - 40.0,
                close=c,
                volume=100 + (i % 20) * 10,
            )
        )
        price = c
    return out


class IndicatorsTests(unittest.TestCase):
    def test_vsi_regime_classification_bands(self) -> None:
        self.assertEqual(classify_vsi_regime(0.6, 0.7), VSI_REGIME_LOW_VOL)
        self.assertEqual(classify_vsi_regime(1.0, 1.0), VSI_REGIME_NORMAL)
        self.assertEqual(classify_vsi_regime(1.5, 1.4), VSI_REGIME_OVERHEATED)
        self.assertEqual(classify_vsi_regime(2.2, 1.5), VSI_REGIME_EXTREME_PANIC)
        self.assertEqual(classify_vsi_regime(1.3, 2.5), VSI_REGIME_EXTREME_PANIC)

    def test_kaufman_er_bounds(self) -> None:
        trend = [100.0 + i for i in range(30)]
        chop = [100.0 + (1.0 if i % 2 == 0 else -1.0) for i in range(30)]
        self.assertAlmostEqual(kaufman_er(trend, 20), 1.0, places=6)
        self.assertLess(kaufman_er(chop, 20), 0.1)

    def test_dv_zscore_is_causal_and_detects_gap_breaker(self) -> None:
        bars = _bars(160)
        snap = compute_dv_zscore(bars[:140])
        self.assertIsNotNone(snap)
        self.assertFalse(snap.gap_breaker_active)

        # Mutate future bars dramatically -> snapshot at bar 140 must be identical
        mutated = list(bars)
        for j in range(140, len(mutated)):
            b = mutated[j]
            mutated[j] = Bar(
                b.ts, b.open * 5, b.high * 5, b.low * 5, b.close * 5, b.volume
            )
        snap_after = compute_dv_zscore(mutated[:140])
        self.assertEqual(snap, snap_after)

        # Inject a 10-ATR adverse gap on the last bar -> gap breaker MUST fire
        gapped = list(bars[:140])
        prev = gapped[-1]
        gapped.append(
            Bar(
                ts=prev.ts + 900,
                open=prev.close - 2500.0,
                high=prev.close - 2450.0,
                low=prev.close - 2600.0,
                close=prev.close - 2550.0,
                volume=500,
            )
        )
        snap_gap = compute_dv_zscore(gapped)
        self.assertIsNotNone(snap_gap)
        self.assertTrue(snap_gap.gap_breaker_active)

    def test_kdas_anchored_vwap_and_fail_closed_boundaries(self) -> None:
        bars = [
            Bar(100, 10, 12, 8, 10, volume=10),  # tp=10
            Bar(200, 20, 22, 18, 20, volume=30),  # tp=20
            Bar(300, 30, 32, 28, 30, volume=10),  # tp=30
        ]
        # From ts=200: (20*30 + 30*10) / 40 = 900/40 = 22.5
        self.assertAlmostEqual(anchored_vwap(bars, 200), 22.5, places=6)
        # Fail-closed when anchor is truncated (before bars[0].ts) or in the future
        self.assertIsNone(anchored_vwap(bars, 50))
        self.assertIsNone(anchored_vwap(bars, 400))

        # Swing low anchor finder excludes bars[-1]
        self.assertEqual(latest_swing_anchor_ts(bars, lookback=10, mode="low"), 100)
        self.assertEqual(latest_swing_anchor_ts(bars, lookback=10, mode="high"), 200)


if __name__ == "__main__":
    unittest.main()
