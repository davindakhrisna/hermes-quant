import unittest
from unittest import mock

import forward
from engine import Bar, Costs, run


class ConstantLong:
    reward_ratio = 1.0

    def signal(self, _bars):
        return 1

    def stop_distance(self, _bars):
        return 1.0


class ForwardTests(unittest.TestCase):
    def test_engine_trade_start_ts_skips_pre_creation_entries(self) -> None:
        bars = [
            Bar(ts=i * 60, open=100, high=102, low=98, close=100, volume=10)
            for i in range(12)
        ]
        result = run(
            bars,
            ConstantLong(),
            Costs(),
            trade_start_ts=300,
        )
        self.assertTrue(result.trades)
        for trade in result.trades:
            self.assertGreater(trade.entry_ts, 300)

    def test_simulate_forward_posts_post_creation_trades_only(self) -> None:
        rows = [
            {
                "ts": i * 60,
                "open": 100,
                "high": 102,
                "low": 98,
                "close": 100,
                "volume": 10,
            }
            for i in range(12)
        ]

        class FakeCore:
            def bars(self, _symbol, _timeframe, _limit=3000):
                return rows

            def price(self, _symbol):
                return {"bid": 99.9, "ask": 100.0}

            def symbol(self, _symbol):
                return {
                    "tick_size": 0.01,
                    "tick_value": 0.01,
                    "swap_long": 0,
                    "swap_short": 0,
                }

            def macro_history(self, _instrument, limit=1000):
                return []

        test = {
            "id": 7,
            "start_bar_ts": "1970-01-01T00:05:00+00:00",
            "workspace": {
                "symbol": "BTCUSDm",
                "timeframe": "M1",
                "instrument": "BTCUSD",
                "strategy_family": "donchian-breakout",
                "params": {},
                "session_start_utc": "",
                "session_end_utc": "",
            },
        }
        with mock.patch("forward.make_strategy", return_value=ConstantLong()):
            payload = forward.simulate_forward(test, FakeCore())
        self.assertGreater(payload["last_bar_ts"], 300)
        self.assertTrue(payload["trades"])
        for trade in payload["trades"]:
            self.assertGreater(trade["opened_at"], 300)
            self.assertGreaterEqual(trade["closed_at"], trade["opened_at"])


if __name__ == "__main__":
    unittest.main()
