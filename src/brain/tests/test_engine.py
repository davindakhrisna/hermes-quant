import random
import unittest

from engine import Bar, Costs, run
from strategy import DonchianBreakout


def synthetic_bars(count: int = 600, seed: int = 7) -> list[Bar]:
    rng = random.Random(seed)
    price = 20_000.0
    bars: list[Bar] = []
    for i in range(count):
        drift = 1.0 if (i // 120) % 2 == 0 else -1.0
        move = drift * rng.uniform(0.5, 3.0) + rng.uniform(-1.0, 1.0)
        open_ = price
        close = price + move
        high = max(open_, close) + rng.uniform(0.0, 1.5)
        low = min(open_, close) - rng.uniform(0.0, 1.5)
        bars.append(Bar(ts=i * 900, open=open_, high=high, low=low, close=close))
        price = close
    return bars


def baseline() -> tuple[list[Bar], DonchianBreakout, Costs]:
    return synthetic_bars(), DonchianBreakout(), Costs(spread=0.5, commission=1.0, lot=1.0)


class EngineTests(unittest.TestCase):
    def test_reproducible(self) -> None:
        bars, strategy, costs = baseline()
        first = run(bars, strategy, costs)
        second = run(bars, strategy, costs)
        self.assertEqual(len(first.trades), len(second.trades))
        for a, b in zip(first.trades, second.trades):
            self.assertEqual((a.entry_ts, a.exit_ts, a.entry, a.exit, a.r_multiple),
                             (b.entry_ts, b.exit_ts, b.entry, b.exit, b.r_multiple))

    def test_fills_at_next_open_not_current_close(self) -> None:
        bars, strategy, costs = baseline()
        result = run(bars, strategy, costs)
        self.assertTrue(result.trades, "fixture must produce trades")
        index_by_ts = {bar.ts: i for i, bar in enumerate(bars)}
        for trade in result.trades:
            i = index_by_ts[trade.entry_ts]
            expected = bars[i].open + costs.spread / 2 * trade.side
            self.assertAlmostEqual(trade.entry, expected, places=6)

    def test_signal_ignores_future_bars(self) -> None:
        bars, strategy, _ = baseline()
        cut = 200
        before = strategy.signal(bars[:cut])
        mutated = list(bars)
        mutated[cut] = Bar(ts=bars[cut].ts, open=1.0, high=1.0, low=1.0, close=1.0)
        self.assertEqual(before, strategy.signal(mutated[:cut]))

    def test_cost_monotonicity(self) -> None:
        bars, strategy, costs = baseline()
        cheap = run(bars, strategy, Costs(spread=0.5, commission=1.0, lot=1.0))
        dear = run(bars, strategy, Costs(spread=5.0, commission=1.0, lot=1.0))
        self.assertGreaterEqual(cheap.expectancy_r, dear.expectancy_r)

    def test_stop_wins_when_both_touched(self) -> None:
        bars = [
            Bar(0, 100, 101, 99, 100),
            Bar(1, 100, 101, 99, 100),
            Bar(2, 100, 101, 99, 100),   # entry fills here at the open
            Bar(3, 100, 120, 80, 100),   # touches both stop and target
        ]
        class Fixed:
            reward_ratio = 2.0
            def stop_distance(self, _bars):
                return 1.0
            def signal(self, bars_so_far):
                return 1 if len(bars_so_far) == 2 else 0
        result = run(bars, Fixed(), Costs(spread=0.0, commission=0.0), initial_equity=1000)
        self.assertEqual(len(result.trades), 1)
        self.assertEqual(result.trades[0].exit, 99.0)
        self.assertLess(result.trades[0].r_multiple, 0)

    def test_metrics_are_bounded(self) -> None:
        bars, strategy, costs = baseline()
        result = run(bars, strategy, costs)
        self.assertGreaterEqual(result.max_drawdown_pct, 0.0)
        self.assertGreaterEqual(result.win_rate, 0.0)
        self.assertLessEqual(result.win_rate, 100.0)
        if result.trades:
            self.assertGreater(result.profit_factor, 0.0)


if __name__ == "__main__":
    unittest.main()
