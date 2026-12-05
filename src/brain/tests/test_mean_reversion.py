import unittest

from engine import Bar
from strategy import MeanReversion, make_strategy


def flat(count, price=100.0):
    # Alternate slightly so the rolling standard deviation is non-zero and a
    # small move stays inside the band.
    closes = [price + (1.0 if i % 2 else -1.0) for i in range(count)]
    return [Bar(ts=i, open=c, high=c + 0.2, low=c - 0.2, close=c) for i, c in enumerate(closes)]


class MeanReversionTests(unittest.TestCase):
    def test_buys_a_stretched_low(self) -> None:
        bars = flat(30)
        bars.append(Bar(ts=30, open=100, high=100, low=88, close=89))
        self.assertEqual(MeanReversion(period=20, z_entry=2.0).signal(bars), 1)

    def test_sells_a_stretched_high(self) -> None:
        bars = flat(30)
        bars.append(Bar(ts=30, open=100, high=112, low=100, close=111))
        self.assertEqual(MeanReversion(period=20, z_entry=2.0).signal(bars), -1)

    def test_no_signal_inside_the_band(self) -> None:
        bars = flat(30)
        bars.append(Bar(ts=30, open=100, high=101, low=99, close=100.5))
        self.assertEqual(MeanReversion(period=20, z_entry=2.0).signal(bars), 0)

    def test_factory_dispatch(self) -> None:
        self.assertIsInstance(make_strategy({"period": 15, "z_entry": 1.5}, "mean-reversion"), MeanReversion)
        self.assertEqual(make_strategy({"period": 15}, "mean-reversion").period, 15)
        self.assertEqual(make_strategy({}, "donchian-breakout").lookback, 20)
