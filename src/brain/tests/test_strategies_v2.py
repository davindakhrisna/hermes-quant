"""Unit tests for StrategySpec v2, all 5 families, and the 5-fixture validator."""

from __future__ import annotations

import math
import unittest

from engine import Bar, Costs, compute_managed_sl, run
from strategies import ALL_FAMILIES, parse_strategy_spec, validate_strategy
from strategy import make_strategy


class StrategyV2AndValidatorTests(unittest.TestCase):
    def test_parse_strategy_spec_handles_v1_and_v2(self) -> None:
        v1 = parse_strategy_spec(
            {"fast": 3, "slow": 8, "stop_atr": 1.2}, "scalp-momentum"
        )
        self.assertEqual(v1.schema_version, 1)
        self.assertEqual(v1.entry["fast"], 3)
        self.assertEqual(v1.exit.stop_atr, 1.2)

        v2 = parse_strategy_spec(
            {
                "schema_version": 2,
                "entry": {"z_base": 1.4, "er_period": 18},
                "regime_filter": {
                    "vsi_enabled": True,
                    "block_regimes": ["extreme_panic", "low_vol_freeze"],
                },
                "exit": {
                    "stop_atr": 1.5,
                    "reward_ratio": 2.0,
                    "be_trigger_r": 1.0,
                    "trail_atr": 1.2,
                    "exit_on_reverse": False,
                    "max_hold_bars": 36,
                },
            },
            "dv-zscore-regime",
        )
        self.assertEqual(v2.schema_version, 2)
        self.assertEqual(v2.entry["z_base"], 1.4)
        self.assertEqual(
            v2.regime_filter.block_regimes, ("extreme_panic", "low_vol_freeze")
        )
        self.assertEqual(v2.exit.be_trigger_r, 1.0)
        self.assertEqual(v2.exit.trail_atr, 1.2)
        self.assertFalse(v2.exit.exit_on_reverse)
        self.assertEqual(v2.exit.max_hold_bars, 36)

    def test_all_five_families_pass_5_fixture_validator(self) -> None:
        for family in ALL_FAMILIES:
            strat = make_strategy({}, family)
            report = validate_strategy(strat)
            self.assertTrue(
                report.passed, f"{family} failed validation: {report.errors}"
            )

    def test_validator_rejects_broken_strategy(self) -> None:
        class BrokenNanStrategy:
            def signal(self, _bars) -> int:
                return 1

            def stop_distance(self, _bars) -> float:
                return math.nan

        report = validate_strategy(BrokenNanStrategy())
        self.assertFalse(report.passed)
        self.assertTrue(report.errors)

    def test_breakeven_and_trailing_sl_parity(self) -> None:
        # Long entry 100, initial stop 95 (1R = 5). Price reaches 106 (+1.2R) -> BE moves SL to 100.
        sl_be = compute_managed_sl(
            side=1,
            entry=100.0,
            initial_stop=95.0,
            current_sl=95.0,
            reference_price=106.0,
            current_atr=2.0,
            be_trigger_r=1.0,
            trail_atr=0.0,
        )
        self.assertEqual(sl_be, 100.0)

        # Price moves to 112 with ATR=2 and trail_atr=1.5 -> trail SL = 109 (> 100)
        sl_trail = compute_managed_sl(
            side=1,
            entry=100.0,
            initial_stop=95.0,
            current_sl=100.0,
            reference_price=112.0,
            current_atr=2.0,
            be_trigger_r=1.0,
            trail_atr=1.5,
        )
        self.assertEqual(sl_trail, 109.0)

        # Pullback to 108 must NEVER loosen SL back below 109!
        sl_no_loosen = compute_managed_sl(
            side=1,
            entry=100.0,
            initial_stop=95.0,
            current_sl=109.0,
            reference_price=108.0,
            current_atr=2.0,
            be_trigger_r=1.0,
            trail_atr=1.5,
        )
        self.assertIsNone(sl_no_loosen)

    def test_engine_breakeven_locks_trade_at_entry(self) -> None:
        bars = [
            Bar(0, 100, 101, 99, 100),
            Bar(1, 100, 101, 99, 100),
            Bar(2, 100, 102, 99, 101),  # fills long at 100, stop=98, tp=106 (3R)
            Bar(
                3, 101, 103, 100, 102.5
            ),  # closes +1.25R -> BE triggers -> stop moves to 100
            Bar(
                4, 102, 102, 99.5, 99.8
            ),  # drops through 100 -> exits at BE (0.0R, NOT -1.0R!)
        ]

        class BeStrat:
            reward_ratio = 3.0
            be_trigger_r = 1.0
            trail_atr = 0.0
            exit_on_reverse = False

            def stop_distance(self, _bars) -> float:
                return 2.0

            def signal(self, bars_so_far) -> int:
                return 1 if len(bars_so_far) == 2 else 0

        res = run(bars, BeStrat(), Costs(spread=0.0, commission=0.0))
        self.assertEqual(len(res.trades), 1)
        self.assertEqual(res.trades[0].exit, 100.0)
        self.assertAlmostEqual(res.trades[0].r_multiple, 0.0, places=6)


if __name__ == "__main__":
    unittest.main()
