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
    return (
        synthetic_bars(),
        DonchianBreakout(),
        Costs(spread=0.5, commission=1.0, lot=1.0),
    )


class EngineTests(unittest.TestCase):
    def test_reproducible(self) -> None:
        bars, strategy, costs = baseline()
        first = run(bars, strategy, costs)
        second = run(bars, strategy, costs)
        self.assertEqual(len(first.trades), len(second.trades))
        for a, b in zip(first.trades, second.trades):
            self.assertEqual(
                (a.entry_ts, a.exit_ts, a.entry, a.exit, a.r_multiple),
                (b.entry_ts, b.exit_ts, b.entry, b.exit, b.r_multiple),
            )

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
        bars, strategy, _costs = baseline()
        cheap = run(bars, strategy, Costs(spread=0.5, commission=1.0, lot=1.0))
        dear = run(bars, strategy, Costs(spread=5.0, commission=1.0, lot=1.0))
        self.assertGreaterEqual(cheap.expectancy_r, dear.expectancy_r)

    def test_stop_wins_when_both_touched(self) -> None:
        bars = [
            Bar(0, 100, 101, 99, 100),
            Bar(1, 100, 101, 99, 100),
            Bar(2, 100, 101, 99, 100),  # entry fills here at the open
            Bar(3, 100, 120, 80, 100),  # touches both stop and target
        ]

        class Fixed:
            reward_ratio = 2.0

            def stop_distance(self, _bars):
                return 1.0

            def signal(self, bars_so_far):
                return 1 if len(bars_so_far) == 2 else 0

        result = run(
            bars, Fixed(), Costs(spread=0.0, commission=0.0), initial_equity=1000
        )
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

    def test_btcusd_r_based_equity_and_exact_1x_spread(self) -> None:
        # BTCUSD at ~$90,000 with $1,500 stop and $20 full spread:
        # Entry pays $10 (half spread) -> 90,010; stop at 88,510; bar 3 hits stop ->
        # exit pays $10 (other half spread) -> net move = -1,510 -> r = -1510/1500.
        # At 0.5% risk_pct on $10,000 equity, equity drops ~$50.33 (NOT -$1,500!).
        bars = [
            Bar(0, 90000, 90200, 89800, 90000),
            Bar(1, 90000, 90200, 89800, 90000),
            Bar(2, 90000, 90500, 89500, 90000),  # fills at 90010, stop=88510
            Bar(3, 90000, 90100, 88000, 88200),  # hits stop
        ]

        class FixedBtc:
            reward_ratio = 2.0

            def stop_distance(self, _bars):
                return 1500.0

            def signal(self, bars_so_far):
                return 1 if len(bars_so_far) == 2 else 0

        res = run(
            bars,
            FixedBtc(),
            Costs(spread=20.0, commission=0.0),
            initial_equity=10_000.0,
            risk_pct=0.5,
        )
        self.assertEqual(len(res.trades), 1)
        expected_r = -1510.0 / 1500.0
        self.assertAlmostEqual(res.trades[0].r_multiple, expected_r, places=6)
        self.assertAlmostEqual(res.equity[-1], 10_000.0 + expected_r * 50.0, places=4)
        self.assertLess(res.max_drawdown_pct, 1.0)
        self.assertAlmostEqual(res.max_drawdown_r, -expected_r, places=6)

    def test_standard_and_cent_fixtures_produce_identical_r(self) -> None:
        bars = [
            Bar(0, 20000, 20020, 19980, 20000),
            Bar(1, 20000, 20020, 19980, 20000),
            Bar(2, 20000, 20010, 19990, 20000),  # entry 20000, stop 19950, tp 20100
            Bar(3, 20000, 20120, 19990, 20110),  # hits TP
        ]

        class FixedIndex:
            reward_ratio = 2.0

            def stop_distance(self, _bars):
                return 50.0

            def signal(self, bars_so_far):
                return 1 if len(bars_so_far) == 2 else 0

        # Standard: tick 0.01 / $0.01 -> $50 risk/lot, $2.50 comm/side ($5 RT) -> -0.1R cost
        std = run(
            bars,
            FixedIndex(),
            Costs(spread=0.0, commission=2.5, tick_size=0.01, tick_value=0.01),
            initial_equity=10_000.0,
        )
        # Cent (x100 USC): tick 0.01 / 0.01 USC -> 50 USC risk/lot, 2.5 USC comm/side -> -0.1R cost
        cent = run(
            bars,
            FixedIndex(),
            Costs(spread=0.0, commission=2.5, tick_size=0.01, tick_value=0.01),
            initial_equity=1_000_000.0,
        )
        self.assertAlmostEqual(std.trades[0].r_multiple, 1.9, places=6)
        self.assertAlmostEqual(
            std.trades[0].r_multiple, cent.trades[0].r_multiple, places=9
        )


if __name__ == "__main__":
    unittest.main()
