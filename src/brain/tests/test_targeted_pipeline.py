from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

import forward
import optimizer


class OptimizerGateBoundaryTests(unittest.TestCase):
    def test_gate_boundaries_reject_each_dimension(self) -> None:
        thresholds = optimizer._thresholds(
            {
                "gate_target_trades": 200,
                "gate_min_expectancy_r": 0.07,
                "gate_min_profit_factor": 1.15,
                "gate_max_drawdown_r": 18.0,
                "gate_min_last50_r": 0.0,
            }
        )
        metrics = {
            "n": 200,
            "exp": 0.07,
            "pf": 1.15,
            "dd": 18.0,
            "last50": 0.0,
        }
        self.assertTrue(optimizer._passed(metrics, thresholds))
        for key, below in {
            "n": 199,
            "exp": 0.069999,
            "pf": 1.149999,
            "dd": 18.0001,
            "last50": -0.0001,
        }.items():
            mutated = dict(metrics)
            mutated[key] = below
            self.assertFalse(optimizer._passed(mutated, thresholds), key)

    def test_optimizer_waits_for_bootstrap_marker(self) -> None:
        class FakeCore:
            def state(self):
                return {"bootstrap_ready": False}

            def canonical_symbols(self):
                raise AssertionError("canonical_symbols called before bootstrap")

        with mock.patch.object(optimizer, "core_client", FakeCore()):
            self.assertEqual(optimizer.poll_once(), 0)

    def test_replay_runway_boundary_skips_before_research(self) -> None:
        latest = datetime(2026, 12, 21, tzinfo=UTC)

        class FakeCore:
            def __init__(self, cursor: datetime) -> None:
                self.cursor = cursor
                self.research_calls = 0

            def canonical_symbols(self):
                return [
                    {
                        "canonical": "XAUUSD",
                        "broker_symbol": "XAUUSDm",
                        "resolved": True,
                    }
                ]

            def workspaces(self):
                return []

            def settings(self):
                return {
                    "gate_target_trades": 200,
                    "gate_min_expectancy_r": 0.07,
                    "gate_min_profit_factor": 1.15,
                    "gate_max_drawdown_r": 18.0,
                    "gate_min_last50_r": 0.0,
                }

            def replay_cursors(self):
                return [
                    {
                        "symbol": "XAUUSDm",
                        "replay_cursor_ts": self.cursor.isoformat(),
                        "realtime_cursor_ts": latest.isoformat(),
                    }
                ]

            def replay_tests(self):
                return []

            def research_bars(self, *_args, **_kwargs):
                self.research_calls += 1
                return []

        boundary = latest - timedelta(days=179)
        allowed = FakeCore(boundary)
        blocked = FakeCore(boundary + timedelta(seconds=1))
        with mock.patch.object(optimizer, "core_client", allowed):
            self.assertEqual(optimizer.poll_once(), 0)
        with mock.patch.object(optimizer, "core_client", blocked):
            self.assertEqual(optimizer.poll_once(), 0)
        self.assertEqual(allowed.research_calls, 1)
        self.assertEqual(blocked.research_calls, 0)


class ForwardReplayWindowTests(unittest.TestCase):
    def test_replay_window_ahead_of_clock_fails_closed(self) -> None:
        recorded = []

        class FakeCore:
            def record_replay_result(self, test_id, trades, last_bar, complete, error):
                recorded.append((test_id, trades, last_bar, complete, error))
                return {"status": "failed"}

        test = {
            "id": 9,
            "start_bar_ts": 1_700_000_000,
            "window_end_ts": 1_800_000_301,
            "workspace": {"symbol": "BTCUSDm", "timeframe": "M15"},
            "profile": {},
        }
        with mock.patch.object(forward.time, "time", return_value=1_800_000_000.0):
            result = forward._run_replay_test(test, FakeCore())
        self.assertIsNone(result)
        self.assertEqual(
            recorded,
            [(9, [], 1_700_000_000, True, "replay_window_ahead_of_clock")],
        )


if __name__ == "__main__":
    unittest.main()
