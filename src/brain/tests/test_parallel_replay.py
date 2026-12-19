from __future__ import annotations

import unittest

from engine import Bar, Costs, run
from simulation import news_blackout_windows, schedule_block_entry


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


if __name__ == "__main__":
    unittest.main()
