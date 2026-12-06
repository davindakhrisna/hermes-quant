"""Regression tests for pre-deployment systematic audit fixes in src/brain."""

from __future__ import annotations

import json
import unittest
import urllib.error
from datetime import UTC, datetime

import news_service
import runner
from engine import Bar, Costs, run
from rsi.orchestrator import evaluate_rsi_trigger
from strategies.validator import validate_strategy
from strategy import ScalpMomentum


class AuditRegressionTests(unittest.TestCase):
    def test_engine_stops_out_on_entry_bar(self) -> None:
        # Signal fires on bar 1 -> fills long at bar 2 open=100, SL=99, TP=102.
        # Bar 2 crashes to low=50 before bar 3 rallies to high=105 -> must stop out on bar 2!
        bars = [
            Bar(0, 100, 100.5, 99.5, 100),
            Bar(1, 100, 100.5, 99.5, 100),
            Bar(2, 100, 100.5, 50.0, 100),
            Bar(3, 100, 105.0, 99.8, 104),
        ]

        class EnterOnBar1:
            reward_ratio = 2.0
            exit_on_reverse = False

            def stop_distance(self, _bars):
                return 1.0

            def signal(self, prefix):
                return 1 if len(prefix) == 2 else 0

        res = run(bars, EnterOnBar1(), Costs(spread=0.0, commission=0.0))
        self.assertEqual(len(res.trades), 1)
        self.assertEqual(res.trades[0].exit_ts, 2)
        self.assertEqual(res.trades[0].exit, 99.0)
        self.assertLess(res.trades[0].r_multiple, 0)

    def test_engine_bar_open_reverse_executes_before_intrabar_extremes(self) -> None:
        bars = [
            Bar(0, 100, 100.5, 99.5, 100),
            Bar(1, 100, 100.5, 99.5, 100),  # +1 -> enters bar 2 open=100, SL=98, TP=104
            Bar(2, 100, 101.0, 99.5, 101),  # -1 -> reverse exit at bar 3 open=101
            Bar(3, 101, 105.0, 90.0, 95),  # touches both SL & TP intrabar AFTER open
        ]

        class FlipStrategy:
            reward_ratio = 2.0
            exit_on_reverse = True

            def stop_distance(self, _bars):
                return 2.0

            def signal(self, prefix):
                if len(prefix) == 2:
                    return 1
                if len(prefix) == 3:
                    return -1
                return 0

        res = run(bars, FlipStrategy(), Costs(spread=0.0, commission=0.0))
        self.assertEqual(len(res.trades), 1)
        self.assertEqual(res.trades[0].exit, 101.0)
        self.assertGreater(res.trades[0].r_multiple, 0)

    def test_bars_fresh_stays_valid_through_second_half_of_h1_candle(self) -> None:
        # 09:00 H1 closed bar stays the newest closed bar until 11:00 (7200s later).
        last_ts = 1_700_000_000
        self.assertTrue(runner.bars_fresh(last_ts, last_ts + 6600, "H1"))
        self.assertFalse(runner.bars_fresh(last_ts, last_ts + 8000, "H1"))

    def test_runner_closes_on_reverse_and_uses_persisted_initial_sl(self) -> None:
        closed: list[str] = []
        modified: list[tuple[str, float]] = []

        class FakeClient:
            def positions(self):
                return [
                    {
                        "ticket": 77,
                        "symbol": "BTCUSDm",
                        "type": 0,
                        "price_open": 90000.0,
                        "sl": 90000.0,  # already moved to BE before restart!
                        "initial_sl": 89000.0,
                        "opened_at": "2026-12-06T00:00:00Z",
                    }
                ]

            def symbol(self, _s):
                return {"digits": 2, "tick_size": 0.01}

            def close_position(self, ticket: str):
                closed.append(ticket)
                return {"ticket": ticket}

            def modify_position(self, ticket: str, sl: float | None = None):
                if sl is not None:
                    modified.append((ticket, sl))
                return {"ticket": ticket, "sl": sl}

        class TrailStrat:
            be_trigger_r = 1.0
            trail_atr = 1.0
            atr_period = 3
            exit_on_reverse = False
            max_hold_bars = 0

        bars = [
            Bar(
                i * 900,
                90000 + i * 200,
                90300 + i * 200,
                89900 + i * 200,
                90200 + i * 200,
            )
            for i in range(10)
        ]
        # Restarted runner has empty initial_stops dict, yet persisted initial_sl keeps trailing alive!
        moved = runner.manage_open_positions(
            FakeClient(),
            {"symbol": "BTCUSDm", "timeframe": "M15"},
            TrailStrat(),
            bars,
            {},
            signal=0,
        )
        self.assertEqual(moved, 1)
        self.assertEqual(len(modified), 1)
        self.assertGreater(modified[0][1], 90000.0)

        # Now reverse signal triggers close_position when exit_on_reverse=True
        class RevStrat(TrailStrat):
            exit_on_reverse = True

        closed_n = runner.manage_open_positions(
            FakeClient(),
            {"symbol": "BTCUSDm", "timeframe": "M15"},
            RevStrat(),
            bars,
            {},
            signal=-1,
        )
        self.assertEqual(closed_n, 1)
        self.assertEqual(closed, ["77"])

    def test_rsi_trigger_reverses_desc_trades_and_emits_strict_json(self) -> None:
        # API returns closed_at DESC: 50 newest trades are -1R losers, 60 oldest are +1R winners.
        desc_trades = [{"r_multiple": -1.0} for _ in range(50)] + [
            {"r_multiple": 1.0} for _ in range(60)
        ]

        class FakeRsiClient:
            def state(self):
                return {"live_workspace_id": 1}

            def workspace(self):
                return {
                    "id": 1,
                    "instrument": "BTCUSD",
                    "symbol": "BTCUSDm",
                    "timeframe": "M15",
                    "strategy_family": "donchian-breakout",
                }

            def trades(self, limit: int = 500, scope: str = "live"):
                return desc_trades[:limit]

            def rsi_cycles(self):
                return []

            def postmortems(self, limit: int = 50):
                return []

            def macro_bias(self, _inst: str):
                return {"stale": True, "directional_bias": 0.0}

            def bars(self, _s: str, _tf: str, _n: int):
                return []

            def price(self, _s: str):
                return {"bid": 90000.0, "ask": 90005.0}

            def symbol(self, _s: str):
                return {"tick_size": 0.01, "digits": 2}

            def knowledge_cards(self, **_kw):
                return []

        res = evaluate_rsi_trigger(FakeRsiClient(), min_sample=50)
        self.assertTrue(res["pending"])
        self.assertLess(res["metrics"]["last_50_expectancy_r"], 0.0)
        # Verify strict RFC 8259 JSON (allow_nan=False) even when all trades are winners
        desc_trades[:] = [{"r_multiple": 1.5} for _ in range(5)]
        res_win = evaluate_rsi_trigger(FakeRsiClient(), min_sample=50)
        encoded = json.dumps(res_win, allow_nan=False)
        self.assertIn("profit_factor", encoded)

    def test_news_halt_clears_local_flag_on_409_conflict(self) -> None:
        class ConflictClient:
            def resume(self):
                raise urllib.error.HTTPError(
                    "http://core/api/resume", 409, "conflict", {}, None
                )

            def state(self):
                return {"halted": True}

        still_halted = news_service.sync_news_halt(
            ConflictClient(),
            datetime(2026, 12, 6, 12, 0, tzinfo=UTC),
            [],
            halted_by_news=True,
        )
        self.assertFalse(still_halted)

    def test_validator_accepts_short_period_scalp_and_rejects_lookahead(self) -> None:
        rep_ok = validate_strategy(ScalpMomentum(fast=3, slow=8))
        self.assertTrue(rep_ok.passed, f"expected pass, got {rep_ok.errors}")

        class PeekingStrategy:
            reward_ratio = 2.0

            def signals(self, bars):
                # Cheats by comparing current close to the final bar in the series!
                end_close = bars[-1].close
                return [1 if b.close < end_close * 0.5 else 0 for b in bars]

            def signal(self, prefix):
                return 0

            def stop_distance(self, _prefix):
                return 1.0

        rep_bad = validate_strategy(PeekingStrategy())
        self.assertFalse(rep_bad.passed)
        self.assertTrue(any("lookahead" in e for e in rep_bad.errors))


if __name__ == "__main__":
    unittest.main()
