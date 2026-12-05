import unittest

from engine import Bar
from strategy import DonchianBreakout, make_strategy


def ramp(start, step, count):
    bars = []
    price = start
    for i in range(count):
        price += step
        bars.append(Bar(ts=i, open=price - step, high=price, low=price - step * 1.2, close=price))
    return bars


class EmaFilterTests(unittest.TestCase):
    def test_breakout_against_downtrend_is_filtered(self) -> None:
        bars = ramp(200, -0.4, 260)
        last = bars[-1]
        bars[-1] = Bar(ts=last.ts, open=last.open, high=last.high, low=last.low,
                       close=max(b.high for b in bars[-21:-1]) + 0.5)
        plain = DonchianBreakout(lookback=20, ema_period=0).signal(bars)
        filtered = DonchianBreakout(lookback=20, ema_period=200).signal(bars)
        self.assertEqual(plain, 1)
        self.assertGreater(DonchianBreakout(ema_period=200)._ema(bars), bars[-1].close)
        self.assertEqual(filtered, 0)

    def test_breakout_with_uptrend_passes(self) -> None:
        bars = ramp(100, 0.4, 260)
        last = bars[-1]
        bars[-1] = Bar(ts=last.ts, open=last.open, high=last.high, low=last.low,
                       close=max(b.high for b in bars[-21:-1]) + 0.5)
        self.assertEqual(DonchianBreakout(lookback=20, ema_period=200).signal(bars), 1)

    def test_factory_defaults(self) -> None:
        strategy = make_strategy({})
        self.assertEqual((strategy.lookback, strategy.ema_period), (20, 0))
        strategy = make_strategy({"lookback": 30, "stop_atr": 2.0, "ema_period": 100})
        self.assertEqual((strategy.lookback, strategy.stop_atr, strategy.ema_period), (30, 2.0, 100))
