import unittest

from engine import Bar, Costs, run
from strategy import DonchianBreakout


def series(count=400):
    bars = []
    price = 100.0
    for i in range(count):
        drift = 0.4 if (i // 40) % 2 == 0 else -0.3
        price += drift
        bars.append(Bar(ts=i * 900, open=price - 0.1, high=price + 0.6,
                        low=price - 0.6, close=price))
    return bars


class BacktestIntegrityTests(unittest.TestCase):
    def test_same_inputs_produce_identical_curve(self) -> None:
        bars = series()
        strategy = DonchianBreakout(lookback=10, stop_atr=1.0)
        first = run(bars, strategy, Costs(spread=0.1))
        second = run(bars, strategy, Costs(spread=0.1))
        self.assertEqual([t.r_multiple for t in first.trades], [t.r_multiple for t in second.trades])
        self.assertEqual(first.equity, second.equity)

    def test_future_bars_do_not_change_past_trades(self) -> None:
        bars = series()
        strategy = DonchianBreakout(lookback=10, stop_atr=1.0)
        baseline = run(bars, strategy, Costs(spread=0.1))
        cutoff = bars[300].ts
        altered = list(bars)
        for i in range(320, len(altered)):
            b = altered[i]
            altered[i] = Bar(ts=b.ts, open=b.open * 1.1, high=b.high * 1.1,
                             low=b.low * 1.1, close=b.close * 1.1)
        changed = run(altered, strategy, Costs(spread=0.1))
        past = [t for t in baseline.trades if t.exit_ts <= cutoff]
        past_changed = [t for t in changed.trades if t.exit_ts <= cutoff]
        self.assertEqual([t.exit_ts for t in past], [t.exit_ts for t in past_changed])
        self.assertEqual([round(t.r_multiple, 6) for t in past],
                         [round(t.r_multiple, 6) for t in past_changed])
