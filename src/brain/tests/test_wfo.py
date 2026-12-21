"""Unit tests for Walk-Forward Validation (WFO) and Multiple-Testing Hurdle."""

from __future__ import annotations

import math
import random
import unittest

from backtest import (
    Bar,
    Costs,
    WFOResult,
    evaluate_wfo_gate,
    multiple_testing_hurdle,
    walk_forward,
)
from strategy import make_strategy


def _series(count: int = 800, seed: int = 11) -> list[Bar]:
    rng = random.Random(seed)
    price = 90_000.0
    out: list[Bar] = []
    for i in range(count):
        drift = 45.0 if (i // 100) % 2 == 0 else -40.0
        move = drift + rng.uniform(-35.0, 35.0)
        o = price
        c = max(1000.0, o + move)
        h = max(o, c) + rng.uniform(5.0, 30.0)
        lo = min(o, c) - rng.uniform(5.0, 30.0)
        out.append(
            Bar(ts=1700000000 + i * 900, open=o, high=h, low=lo, close=c, volume=100)
        )
        price = c
    return out


class WFOTests(unittest.TestCase):
    def test_walk_forward_is_deterministic_and_hashes_match(self) -> None:
        bars = _series(800)
        params = {"lookback": 15, "stop_atr": 1.5, "reward_ratio": 2.0}
        first = walk_forward(
            bars,
            lambda: make_strategy(params, "donchian-breakout"),
            Costs(spread=10.0),
            family="donchian-breakout",
            params=params,
            folds=4,
        )
        second = walk_forward(
            bars,
            lambda: make_strategy(params, "donchian-breakout"),
            Costs(spread=10.0),
            family="donchian-breakout",
            params=params,
            folds=4,
        )
        self.assertEqual(len(first.folds), 4)
        self.assertEqual(first, second)
        self.assertTrue(first.data_hash)
        self.assertTrue(first.config_hash)
        if first.total_oos_n >= 30:
            self.assertGreater(first.oos_psr, 0.0)
            self.assertLessEqual(first.oos_psr, 1.0)
        self.assertTrue(math.isfinite(first.oos_sharpe))

    def test_multiple_testing_hurdle_increases_monotonically(self) -> None:
        h1 = multiple_testing_hurdle(0.08, 1)
        h10 = multiple_testing_hurdle(0.08, 10)
        h50 = multiple_testing_hurdle(0.08, 50)
        self.assertAlmostEqual(h1, 0.08, places=6)
        self.assertGreater(h10, h1)
        self.assertGreater(h50, h10)

    def test_evaluate_wfo_gate_accepts_strong_and_rejects_weak(self) -> None:
        strong = WFOResult(
            total_oos_n=24,
            oos_expectancy_r=0.35,
            oos_profit_factor=1.8,
            oos_max_dd_r=3.5,
            positive_folds=3,
            positive_fold_ratio=0.75,
        )
        passed, reasons = evaluate_wfo_gate(strong, n_trials=5)
        self.assertTrue(passed, reasons)

        weak_trials = WFOResult(
            total_oos_n=24,
            oos_expectancy_r=0.10,
            oos_profit_factor=1.4,
            oos_max_dd_r=3.5,
            positive_folds=3,
            positive_fold_ratio=0.75,
        )
        # 50 trials raises hurdle well above 0.10R -> MUST reject!
        passed_weak, reasons_weak = evaluate_wfo_gate(weak_trials, n_trials=50)
        self.assertFalse(passed_weak)
        self.assertTrue(any("hurdle" in r for r in reasons_weak))

    def test_min_psr_gate_is_opt_in_and_uses_candidate_psr(self) -> None:
        strong = WFOResult(
            total_oos_n=200,
            oos_expectancy_r=0.35,
            oos_profit_factor=1.8,
            oos_max_dd_r=3.5,
            oos_psr=0.97,
            positive_folds=3,
            positive_fold_ratio=0.75,
        )
        passed, reasons = evaluate_wfo_gate(strong, min_psr=0.95)
        self.assertTrue(passed, reasons)
        passed, reasons = evaluate_wfo_gate(strong, min_psr=0.99)
        self.assertFalse(passed)
        self.assertTrue(any("oos_psr" in r for r in reasons))


if __name__ == "__main__":
    unittest.main()
