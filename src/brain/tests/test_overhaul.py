from __future__ import annotations

import unittest

from engine import Bar, Costs, run
from optimizer import _metrics, _passed, _thresholds
from runner import in_utc_session
from strategy import MeanReversion


class FixedSignal:
    reward_ratio = 1.0
    exit_on_reverse = False

    def __init__(self, signals: list[int]) -> None:
        self._signals = signals

    def signals(self, bars):
        return self._signals

    def stop_distance(self, bars):
        return 1.0


class CalendarGateTests(unittest.TestCase):
    def test_daily_loss_halt_resets_on_next_calendar_day(self) -> None:
        bars = []
        for i in range(240):
            phase = i % 4
            if phase == 0:
                o, hi, lo, c = 100.0, 100.0, 100.0, 100.0
            elif phase == 1:
                o, hi, lo, c = 100.0, 100.2, 99.8, 99.8
            elif phase == 2:
                o, hi, lo, c = 99.8, 99.9, 98.4, 98.5
            else:
                o, hi, lo, c = 98.5, 99.2, 98.4, 99.0
            bars.append(
                Bar(
                    ts=1704067200 + i * 3600, open=o, high=hi, low=lo, close=c, volume=1
                )
            )
        signals = [1 if i % 4 == 1 else 0 for i in range(len(bars))]
        result = run(
            bars,
            FixedSignal(signals),
            Costs(spread=0.0),
            guardrails={"max_consec_losses": 1},
        )
        self.assertGreater(
            len(result.trades), 1, "calendar halt must reset after day rollover"
        )
        self.assertGreater(result.trades[-1].entry_ts, bars[30].ts)

    def test_optimizer_gate_threshold_check(self) -> None:
        thresholds = _thresholds(
            {
                "gate_target_trades": 200,
                "gate_min_expectancy_r": 0.08,
                "gate_min_profit_factor": 1.15,
                "gate_max_drawdown_r": 18.0,
                "gate_min_last50_r": 0.0,
            }
        )
        metrics = _metrics([0.2] * 200)
        self.assertTrue(_passed(metrics, thresholds))
        metrics["dd"] = 19.0
        self.assertFalse(_passed(metrics, thresholds))

    def test_runner_session_gate_enforces_utc_window(self) -> None:
        ts = 1704067200 + 7 * 3600
        self.assertTrue(in_utc_session(ts, "00:00", "23:59"))
        self.assertFalse(in_utc_session(ts, "13:00", "21:00"))
        self.assertTrue(in_utc_session(1704067200 + 14 * 3600, "13:00", "21:00"))
        self.assertTrue(in_utc_session(1704067200 + 23 * 3600, "22:00", "02:00"))

    def test_mean_reversion_filters_are_causal(self) -> None:
        bars = [
            Bar(
                ts=i * 900,
                open=100 + i * 0.01,
                high=101 + i * 0.01,
                low=99 + i * 0.01,
                close=100 + i * 0.01,
                volume=10,
            )
            for i in range(260)
        ]
        strategy = MeanReversion(
            period=10,
            z_entry=1.5,
            trend_ema=50,
            rsi_buy_max=45.0,
            rsi_sell_min=55.0,
            atr_ratio_cap=1.5,
        )
        original = strategy.signals(bars)
        mutated = list(bars)
        mutated[-1] = Bar(
            ts=mutated[-1].ts, open=999, high=999, low=1, close=1, volume=10
        )
        self.assertEqual(original[:-1], strategy.signals(mutated)[:-1])


if __name__ == "__main__":
    unittest.main()
