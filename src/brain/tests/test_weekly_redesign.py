from __future__ import annotations

import unittest
from datetime import UTC, datetime
from unittest import mock

import optimizer
from engine import Bar, Costs, Result, Trade, run
from strategies import ALL_FAMILIES, parse_strategy_spec
from strategy import make_strategy


class AlwaysLong:
    reward_ratio = 2.0
    exit_on_reverse = False

    def signals(self, bars):
        return [1 for _ in bars]

    def stop_distance(self, bars):
        return 0.1


def instant_stop_bars(start_ts: int, count: int) -> list[Bar]:
    bars = []
    for i in range(count):
        ts = start_ts + i * 3600
        bars.append(Bar(ts, 100.0, 100.5, 99.5, 100.0, 10))
    return bars


class DailyCapEngineTests(unittest.TestCase):
    def test_cap_one_entry_per_trading_day_and_zero_is_unlimited(self) -> None:
        start = int(datetime(2026, 1, 5, 7, 0, tzinfo=UTC).timestamp())
        bars = instant_stop_bars(start, 60)
        capped = run(
            bars,
            AlwaysLong(),
            Costs(),
            initial_equity=10_000.0,
            risk_pct=0.25,
            session_start_utc="07:00",
            max_trades_per_day=1,
        )
        unlimited = run(
            bars,
            AlwaysLong(),
            Costs(),
            initial_equity=10_000.0,
            risk_pct=0.25,
            session_start_utc="07:00",
            max_trades_per_day=0,
        )
        entry_days = [
            datetime.fromtimestamp(t.entry_ts, tz=UTC).date() for t in capped.trades
        ]
        self.assertTrue(capped.trades)
        self.assertEqual(len(entry_days), len(set(entry_days)))
        self.assertGreater(len(unlimited.trades), len(capped.trades))
        self.assertGreater(len(capped.trades), 1)

    def test_cap_resets_at_session_boundary_not_utc_midnight(self) -> None:
        # Monday 22:00 UTC through Tuesday 01:00 UTC: with a 22:00 session start
        # everything belongs to Monday's trading day; with midnight start the
        # entries on Monday and Tuesday are separate trading days.
        monday_evening = int(datetime(2026, 1, 5, 22, 0, tzinfo=UTC).timestamp())
        bars = instant_stop_bars(monday_evening, 4)
        late_session = run(
            bars,
            AlwaysLong(),
            Costs(),
            session_start_utc="22:00",
            max_trades_per_day=1,
        )
        midnight_session = run(
            bars,
            AlwaysLong(),
            Costs(),
            session_start_utc="00:00",
            max_trades_per_day=1,
        )
        self.assertEqual(len(late_session.trades), 1)
        self.assertEqual(len(midnight_session.trades), 2)

    def test_negative_daily_cap_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            run(instant_stop_bars(0, 4), AlwaysLong(), Costs(), max_trades_per_day=-1)

    def test_zero_length_session_means_24_7(self) -> None:
        bars = instant_stop_bars(0, 6)
        day = int(datetime(2026, 1, 5, 0, 0, tzinfo=UTC).timestamp())
        bars = instant_stop_bars(day, 6)
        result = run(
            bars,
            AlwaysLong(),
            Costs(),
            session_start_utc="00:00",
            session_end_utc="00:00",
            max_trades_per_day=1,
        )
        self.assertTrue(result.trades)

    def test_consecutive_loss_guard_resets_at_session_boundary(self) -> None:
        start = int(datetime(2026, 1, 5, 0, 0, tzinfo=UTC).timestamp())
        bars = instant_stop_bars(start, 72)
        result = run(
            bars,
            AlwaysLong(),
            Costs(),
            guardrails={"max_consec_losses": 2},
        )
        by_day: dict = {}
        for trade in result.trades:
            day = datetime.fromtimestamp(trade.entry_ts, tz=UTC).date()
            by_day[day] = by_day.get(day, 0) + 1
        self.assertGreaterEqual(len(by_day), 2)
        self.assertTrue(all(count <= 2 for count in by_day.values()))
        self.assertEqual(max(by_day.values()), 2)


class StrategySpecDailyCapTests(unittest.TestCase):
    def test_valid_cap_is_parsed_from_flat_and_nested_specs(self) -> None:
        flat = parse_strategy_spec({"max_trades_per_day": 1}, "weekly-sniper")
        self.assertEqual(flat.max_trades_per_day, 1)
        nested = parse_strategy_spec(
            {"schema_version": 2, "entry": {"max_trades_per_day": 2}},
            "weekly-sniper",
        )
        self.assertEqual(nested.max_trades_per_day, 2)
        self.assertEqual(parse_strategy_spec({}, "weekly-sniper").max_trades_per_day, 0)

    def test_invalid_caps_fail_loudly(self) -> None:
        for bad in (-1, 1.5, "abc", True, 21):
            with self.subTest(value=bad), self.assertRaises((ValueError, TypeError)):
                parse_strategy_spec({"max_trades_per_day": bad}, "weekly-sniper")

    def test_weekly_sniper_is_registered_and_validates(self) -> None:
        self.assertIn("weekly-sniper", ALL_FAMILIES)
        strategy = make_strategy({}, "weekly-sniper")
        self.assertEqual(strategy.reward_ratio, 2.0)
        self.assertEqual(len(strategy.signals([])), 0)


class WeeklyMetricsTests(unittest.TestCase):
    def test_effective_target_trades_matches_replay_window_cap(self) -> None:
        self.assertEqual(optimizer._effective_target_trades(200, 0), 200)
        self.assertEqual(optimizer._effective_target_trades(200, 1), 120)
        self.assertEqual(optimizer._effective_target_trades(90, 1), 90)
        self.assertEqual(optimizer._effective_target_trades(200, 2), 200)

    def test_weekly_metrics_groups_by_exit_week_and_includes_empty_weeks(self) -> None:
        first = datetime(2026, 1, 5, 12, 0, tzinfo=UTC).timestamp()
        second = datetime(2026, 1, 19, 12, 0, tzinfo=UTC).timestamp()

        def trade(r: float, ts: float) -> Trade:
            return Trade(
                entry_ts=int(ts),
                exit_ts=int(ts),
                side=1,
                entry=100.0,
                exit=101.0,
                stop=99.0,
                target=102.0,
                r_multiple=r,
                costs=0.0,
            )

        trades = [trade(2.0, first), trade(-1.0, second), trade(1.0, second)]
        metrics = optimizer._weekly_metrics(trades, first, first + 21 * 86400)
        # 21-day span = 3 weeks; week 1 +2R, week 3 = 0R, middle empty.
        self.assertEqual(metrics["weeks_with_trades"], 2)
        self.assertAlmostEqual(metrics["weekly_avg"], 2.0 / 3.0, places=6)
        self.assertEqual(metrics["weekly_worst"], 0.0)

    def test_candidate_evaluation_wires_family_and_daily_cap(self) -> None:
        captured: dict = {}

        def fake_simulate(ws, profile, bars, costs, **kwargs):
            captured["workspace"] = ws
            captured["kwargs"] = kwargs
            return Result()

        windows = [
            {
                "symbol": "BTCUSD",
                "timeframe": "M15",
                "start": 0.0,
                "end": 180 * 86400.0,
                "bars": [],
                "news": [],
            }
        ]
        candidate = {
            "family": "weekly-sniper",
            "max_trades_per_day": 1,
            "exit": {"stop_atr": 1.5, "reward_ratio": 2.0},
        }
        with mock.patch.object(
            optimizer.simulation, "simulate", side_effect=fake_simulate
        ):
            score, _ = optimizer._evaluate_candidate(
                candidate,
                windows,
                Costs(),
                {},
                optimizer._profile({}),
                optimizer._thresholds({}),
            )
        self.assertLess(score, 1e8)
        self.assertEqual(captured["workspace"]["strategy_family"], "weekly-sniper")
        self.assertEqual(captured["workspace"]["params"]["max_trades_per_day"], 1)
        self.assertEqual(captured["kwargs"]["max_trades"], 120)


if __name__ == "__main__":
    unittest.main()
