from __future__ import annotations

import unittest
from unittest import mock

from engine import Bar, Costs, run
from simulation import news_blackout_windows, schedule_block_entry, simulate


class ConstantLong:
    reward_ratio = 1.0
    exit_on_reverse = False

    def signal(self, _bars):
        return 1

    def stop_distance(self, _bars):
        return 1.0


class ParallelReplayTests(unittest.TestCase):
    def _bars(self, count: int = 12) -> list[Bar]:
        return [
            Bar(ts=i * 3600, open=100, high=101, low=99, close=100, volume=1)
            for i in range(count)
        ]

    def test_news_windows_fail_closed_for_tier1_and_tier2(self) -> None:
        windows = news_blackout_windows(
            [{"ts": 10000, "tier": 1}, {"ts": 30000, "tier": 2}]
        )
        self.assertEqual(windows[0], (10000 - 7200, 10000 + 1800))
        self.assertEqual(windows[1], (30000 - 1800, 30000 + 1800))

    def test_news_window_blocks_entries(self) -> None:
        bars = self._bars()
        result = run(
            bars,
            ConstantLong(),
            Costs(),
            news_windows=[(0, 100000)],
        )
        self.assertEqual(len(result.trades), 0)

    def test_dst_schedule_blocks_both_winter_and_summer(self) -> None:
        # Friday 16:00 ET in winter (EST=UTC-5) and summer (EDT=UTC-4).
        self.assertTrue(schedule_block_entry(1768597200, True, False))
        self.assertTrue(schedule_block_entry(1784318400, True, False))
        # Tuesday 12:00 ET should remain open.
        self.assertFalse(schedule_block_entry(1768323600, True, False))

    def test_kill_drawdown_guardrail_fails_candidate(self) -> None:
        bars = self._bars()
        result = run(
            bars,
            ConstantLong(),
            Costs(),
            risk_pct=100.0,
            guardrails={
                "kill_dd_pct": 5.0,
                "dd_mode": "static",
                "daily_dd_pct": 90.0,
                "weekly_dd_pct": 95.0,
            },
        )
        self.assertTrue(result.failure_reason.startswith("account_kill_dd_breach"))

    def test_window_end_and_max_trades_stop_processing(self) -> None:
        bars = self._bars(30)
        result = run(
            bars,
            ConstantLong(),
            Costs(),
            window_end_ts=bars[6].ts,
            max_trades=1,
            trade_start_ts=0,
        )
        self.assertLessEqual(len(result.trades), 1)
        for trade in result.trades:
            self.assertLessEqual(trade.exit_ts, bars[6].ts)

    def test_paper_simulation_can_ignore_weekend_holding(self) -> None:
        # Saturday 2026-12-19 12:00 UTC, inside the weekend block window.
        saturday = 1797672000
        bars = [
            Bar(ts=saturday + i * 900, open=100, high=102, low=98, close=100, volume=1)
            for i in range(12)
        ]
        workspace = {
            "strategy_family": "donchian-breakout",
            "params": {},
            "session_start_utc": "00:00",
            "session_end_utc": "23:59",
        }
        profile = {
            "no_weekend_holding": True,
            "no_overnight_holding": False,
            "max_risk_pct": 0.5,
        }
        with mock.patch("simulation.make_strategy", return_value=ConstantLong()):
            gated = simulate(workspace, profile, bars, Costs(), start_ts=saturday - 1)
            paper = simulate(
                workspace,
                profile,
                bars,
                Costs(),
                start_ts=saturday - 1,
                ignore_weekend_holding=True,
            )
        self.assertEqual(len(gated.trades), 0)
        self.assertGreater(len(paper.trades), 0)

    def test_engine_exposes_open_position_snapshot(self) -> None:
        bars = [
            Bar(
                ts=1797672000 + i * 900,
                open=100,
                high=100.5,
                low=99.5,
                close=100,
                volume=1,
            )
            for i in range(8)
        ]
        result = run(bars, ConstantLong(), Costs(), trade_start_ts=1797672000 - 1)
        self.assertEqual(len(result.trades), 0)
        self.assertIsNotNone(result.open_trade)
        self.assertEqual(result.open_trade.side, 1)
        self.assertAlmostEqual(result.open_trade.stop, 99.0)


if __name__ == "__main__":
    unittest.main()
