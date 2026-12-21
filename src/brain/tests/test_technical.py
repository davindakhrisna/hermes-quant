"""Unit tests for the causal technical indicators and technical-basic family."""

from __future__ import annotations

import math
import unittest

from engine import Bar
from indicators.technical import (
    adx_last,
    bollinger_last,
    obv_series,
    rsi_last,
    rsi_series,
)
from strategies import TechnicalBasic
from strategy import make_strategy


def _trend(
    count: int, step: float, volume_base: int = 100, volume_step: int = 1
) -> list[Bar]:
    bars: list[Bar] = []
    price = 1000.0
    for i in range(count):
        open_price = price
        close = price + step
        bars.append(
            Bar(
                ts=i * 900,
                open=open_price,
                high=max(open_price, close) + 1.0,
                low=min(open_price, close) - 1.0,
                close=close,
                volume=volume_base + i * volume_step,
            )
        )
        price = close
    return bars


class TechnicalIndicatorTests(unittest.TestCase):
    def test_rsi_wilder_series_handles_trends_and_flat(self) -> None:
        up = [100.0 + i for i in range(30)]
        down = [100.0 - i for i in range(30)]
        flat = [100.0] * 30
        values = rsi_series(up, period=14)
        self.assertTrue(all(math.isnan(value) for value in values[:14]))
        self.assertEqual(rsi_last(up, period=14), 100.0)
        self.assertEqual(rsi_last(down, period=14), 0.0)
        self.assertEqual(rsi_last(flat, period=14, flat_value=100.0), 100.0)
        self.assertTrue(math.isnan(rsi_last(flat, period=14, flat_value=math.nan)))
        with self.assertRaises(ValueError):
            rsi_series(up, period=0)

    def test_bollinger_uses_population_std_and_returns_none_on_warmup(self) -> None:
        self.assertIsNone(bollinger_last([1.0, 2.0], window=3))
        mid, upper, lower = bollinger_last(
            [1.0, 2.0, 3.0, 4.0, 5.0], window=5, num_std=2.0
        )
        self.assertAlmostEqual(mid, 3.0)
        self.assertAlmostEqual(upper, 3.0 + 2.0 * math.sqrt(2.0))
        self.assertAlmostEqual(lower, 3.0 - 2.0 * math.sqrt(2.0))
        mid, upper, lower = bollinger_last([5.0] * 20, window=20)
        self.assertEqual((mid, upper, lower), (5.0, 5.0, 5.0))

    def test_adx_detects_trend_and_collapses_on_flat(self) -> None:
        up = _trend(120, 2.0)
        down = _trend(120, -2.0)
        flat = [Bar(i, 100.0, 100.0, 100.0, 100.0, 0) for i in range(40)]
        self.assertAlmostEqual(adx_last(up, period=14), 100.0)
        self.assertAlmostEqual(adx_last(down, period=14), 100.0)
        self.assertEqual(adx_last(flat, period=14), 0.0)
        self.assertTrue(math.isnan(adx_last(up[:20], period=14)))
        with self.assertRaises(ValueError):
            adx_last(up, period=0)

    def test_obv_signs_volume_and_tracks_flat_closes(self) -> None:
        closes = [10.0, 11.0, 10.0, 10.0, 12.0]
        volumes = [5, 8, 4, 9, 3]
        self.assertEqual(obv_series(closes, volumes), [0.0, 8.0, 4.0, 4.0, 7.0])
        with self.assertRaises(ValueError):
            obv_series(closes, [1, 2])


class TechnicalBasicTests(unittest.TestCase):
    def test_long_and_short_on_confirmed_trends(self) -> None:
        strategy = make_strategy({}, "technical-basic")
        self.assertIsInstance(strategy, TechnicalBasic)
        self.assertEqual(strategy.signal(_trend(120, 2.0)), 1)
        self.assertEqual(strategy.signal(_trend(120, -2.0)), -1)
        flat = [Bar(i, 100.0, 100.0, 100.0, 100.0, 0) for i in range(120)]
        self.assertEqual(strategy.signal(flat), 0)
        self.assertEqual(strategy.signal(_trend(20, 2.0)), 0)

    def test_volume_filter_can_be_disabled_and_params_parse(self) -> None:
        strategy = make_strategy(
            {
                "schema_version": 2,
                "entry": {
                    "ema_fast": 8,
                    "ema_slow": 21,
                    "adx_threshold": 20,
                    "bb_window": 15,
                    "rsi_period": 9,
                    "volume_filter": False,
                },
                "exit": {"stop_atr": 1.2, "reward_ratio": 1.8, "trail_atr": 1.0},
            },
            "technical-basic",
        )
        self.assertEqual(strategy.ema_fast, 8)
        self.assertEqual(strategy.ema_slow, 21)
        self.assertFalse(strategy.volume_filter)
        self.assertEqual(strategy.trail_atr, 1.0)
        self.assertTrue(strategy.stop_distance(_trend(120, 2.0)) > 0)
        no_volume = _trend(120, 2.0, volume_base=0, volume_step=0)
        self.assertEqual(strategy.signal(no_volume), 1)
        strict = make_strategy({}, "technical-basic")
        self.assertEqual(strict.signal(no_volume), 0)

    def test_invalid_parameters_fail_loudly(self) -> None:
        with self.assertRaises(ValueError):
            TechnicalBasic(ema_fast=20, ema_slow=10)
        with self.assertRaises(ValueError):
            TechnicalBasic(rsi_oversold=75, rsi_overbought=70)
        with self.assertRaises(ValueError):
            TechnicalBasic(bb_std=0)


if __name__ == "__main__":
    unittest.main()
