"""Regression tests for the brain audit fixes."""

from __future__ import annotations

import io
import json
import math
import tempfile
import threading
import time
import unittest
import urllib.error
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import app
import backtest.wfo as wfo_module
import backtest_cli
import core_client
import forward
import news_service
import optimizer
import runner
import simulation
from backtest import WFOResult, walk_forward
from engine import Bar, Costs, Result, run
from indicators.common import ema_last, ema_series
from indicators.technical import obv_series
from macro.bias import MACRO_MIN_CONFIDENCE, macro_opposes
from rsi import orchestrator as rsi_orchestrator
from rsi.orchestrator import propose_draft_via_gate
from strategies import ALL_FAMILIES, parse_strategy_spec
from strategy import make_strategy


def _bars(count: int = 120, start: int = 1_700_000_000, step: int = 900) -> list[Bar]:
    bars: list[Bar] = []
    price = 1000.0
    for i in range(count):
        delta = 2.0 if (i // 25) % 2 == 0 else -1.5
        open_ = price
        close = max(1.0, open_ + delta + (0.4 if i % 3 == 0 else -0.2))
        high = max(open_, close) + 0.5
        low = min(open_, close) - 0.5
        bars.append(
            Bar(
                ts=start + i * step,
                open=open_,
                high=high,
                low=low,
                close=close,
                volume=100 + (i % 17) * 10,
            )
        )
        price = close
    return bars


def _rows(count: int = 120, start: int = 1_700_000_000, step: int = 900) -> list[dict]:
    return [
        {
            "ts": b.ts,
            "open": b.open,
            "high": b.high,
            "low": b.low,
            "close": b.close,
            "volume": b.volume,
        }
        for b in _bars(count, start, step)
    ]


def _symbol(**overrides) -> dict:
    base = {
        "tick_size": 0.01,
        "tick_value": 0.01,
        "volume_step": 0.01,
        "volume_min": 0.01,
        "volume_max": 100.0,
        "digits": 2,
        "commission": 0.0,
        "swap_long": 0.0,
        "swap_short": 0.0,
    }
    base.update(overrides)
    return base


class _FixedStrategy:
    reward_ratio = 2.0
    be_trigger_r = 0.0
    trail_atr = 0.0
    exit_on_reverse = False
    max_hold_bars = 0
    atr_period = 14

    def __init__(self, signal: int = 1) -> None:
        self._signal = signal

    def signal(self, _bars) -> int:
        return self._signal

    def signals(self, bars) -> list[int]:
        return [self._signal] * len(bars)

    def stop_distance(self, _bars) -> float:
        return 10.0


def _runner_rows(count: int = 60, last_ts: int | None = None) -> list[dict]:
    last_ts = int(time.time()) - 900 if last_ts is None else last_ts
    start = last_ts - (count - 1) * 900
    rows = []
    price = 100.0
    for i in range(count):
        rows.append(
            {
                "ts": start + i * 900,
                "open": price,
                "high": price + 0.5,
                "low": price - 0.5,
                "close": price + 0.1,
                "volume": 100,
            }
        )
    return rows


def _runner_workspace(**overrides) -> dict:
    base = {
        "id": 1,
        "symbol": "BTCUSDm",
        "instrument": "BTCUSD",
        "timeframe": "M15",
        "strategy_family": "donchian-breakout",
        "params": {},
        "session_start_utc": "00:00",
        "session_end_utc": "00:00",
        "entries_today": 0,
    }
    base.update(overrides)
    return base


def _runner_settings(**overrides) -> dict:
    base = {
        "execution_mode": "auto",
        "max_risk_pct": 0.5,
        "no_weekend_holding": False,
        "no_overnight_holding": False,
        "whatsapp_verified": True,
    }
    base.update(overrides)
    return base


def _run_runner(
    settings=None,
    place_side_effect=None,
    *,
    iterations: int = 1,
    workspace: dict | None = None,
    rows: list[dict] | None = None,
    bars_fn=None,
    strategy=None,
) -> tuple[mock.Mock, mock.Mock, str]:
    wait_calls = {"n": 0}

    def fake_wait(_stop, _seconds):
        wait_calls["n"] += 1
        return wait_calls["n"] >= iterations

    workspace = workspace or _runner_workspace()
    rows = rows if rows is not None else _runner_rows()
    place_mock = mock.Mock()
    if place_side_effect is not None:
        place_mock.side_effect = place_side_effect
    else:
        place_mock.return_value = {"state": "filled", "intent_id": 1}
    settings_mock = mock.Mock()
    if isinstance(settings, Exception) or callable(settings):
        settings_mock.side_effect = settings
    else:
        settings_mock.return_value = settings or _runner_settings()
    symbol_mock = mock.Mock(return_value=_symbol())
    bars_mock = (
        mock.Mock(side_effect=bars_fn) if bars_fn else mock.Mock(return_value=rows)
    )
    out = io.StringIO()
    with (
        mock.patch.object(
            runner.core_client,
            "state",
            return_value={
                "halted": False,
                "live_workspace_id": 1,
                "open_positions": 0,
                "allow_live": True,
                "equity": 10_000.0,
            },
        ),
        mock.patch.object(runner.core_client, "workspace", return_value=workspace),
        mock.patch.object(runner.core_client, "settings", settings_mock),
        mock.patch.object(runner.core_client, "bars", bars_mock),
        mock.patch.object(runner.core_client, "symbol", symbol_mock),
        mock.patch.object(
            runner.core_client, "price", return_value={"bid": 100.0, "ask": 100.01}
        ),
        mock.patch.object(runner.core_client, "place", place_mock),
        mock.patch.object(
            runner.core_client,
            "whatsapp_runtime",
            return_value={"verified": True, "lead_seconds": 300},
        ),
        mock.patch.object(runner.core_client, "enqueue_notification", return_value={}),
        mock.patch.object(runner.core_client, "record_copilot_signal", return_value={}),
        mock.patch.object(runner.postmortem, "review", return_value=0),
        mock.patch.object(
            runner.rsi, "evaluate_rsi_trigger", return_value={"pending": False}
        ),
        mock.patch.object(
            runner, "make_strategy", return_value=strategy or _FixedStrategy()
        ),
        mock.patch.object(runner, "_wait", side_effect=fake_wait),
        redirect_stdout(out),
    ):
        rc = runner.main(stop_event=None)
    if rc != 0:
        raise AssertionError(f"runner.main returned {rc}")
    return place_mock, mock.Mock(), out.getvalue()


class RunnerFailClosedTests(unittest.TestCase):
    def test_settings_failure_or_bad_mode_never_places(self) -> None:
        cases = [
            OSError("core down"),
            _runner_settings(execution_mode="bogus"),
            {
                "max_risk_pct": 0.5,
                "no_weekend_holding": False,
                "no_overnight_holding": False,
            },
            _runner_settings(max_risk_pct=None),
            _runner_settings(max_risk_pct=float("nan")),
            {"execution_mode": "auto"},
        ]
        for settings in cases:
            with self.subTest(settings=settings):
                place, _, out = _run_runner(settings=settings)
                self.assertEqual(place.call_count, 0)
                self.assertTrue(
                    "skipped" in out
                    or "blocked" in out
                    or "unavailable" in out
                    or "invalid" in out
                )

    def test_auto_mode_places_filled_intent(self) -> None:
        place, _, _ = _run_runner()
        self.assertEqual(place.call_count, 1)
        intent = place.call_args.args[0]
        self.assertEqual(intent["side"], "buy")
        self.assertGreater(intent["volume"], 0)

    def test_http_errors_are_logged_and_not_retried_same_bar(self) -> None:
        def http_error(code: int, payload: dict) -> urllib.error.HTTPError:
            body = io.BytesIO(json.dumps(payload).encode())
            return urllib.error.HTTPError(
                "http://core/api/intents", code, "error", {}, body
            )

        cases = [
            (
                422,
                {"state": "rejected", "reason": "risk:max-trades"},
                1,
                "risk:max-trades",
            ),
            (
                503,
                {"state": "unknown", "reason": "broker timeout"},
                1,
                "broker timeout",
            ),
            (400, {"error": "bad sl"}, 1, "bad sl"),
            (
                200,
                {"state": "unknown", "reason": "ambiguous fill"},
                1,
                "ambiguous fill",
            ),
        ]
        for status, payload, expected_calls, needle in cases:
            with self.subTest(status=status, payload=payload):
                if status == 200:
                    side_effect = [payload]
                else:
                    side_effect = [http_error(status, payload)]
                place, _, out = _run_runner(place_side_effect=side_effect, iterations=2)
                self.assertEqual(place.call_count, expected_calls)
                self.assertIn(needle, out)
                self.assertTrue(
                    "unknown" in out or "rejected" in out or "client error" in out
                )

    def test_transient_503_retries_safely(self) -> None:
        body = io.BytesIO(b'{"error":"database restart"}')
        err = urllib.error.HTTPError(
            "http://core/api/intents", 503, "unavailable", {}, body
        )
        place, _, out = _run_runner(
            place_side_effect=[err, {"state": "filled"}], iterations=2
        )
        self.assertEqual(place.call_count, 2)
        self.assertIn("service error", out)

    def test_effective_risk_and_schedule_fail_closed_without_settings(self) -> None:
        self.assertEqual(runner.effective_risk_pct({}, None), 0.0)
        self.assertEqual(
            runner.effective_risk_pct({"params": {}}, {"max_risk_pct": 0}), 0.0
        )
        self.assertEqual(
            runner.effective_risk_pct(
                {"params": {"risk_pct": float("nan")}}, {"max_risk_pct": 0.5}
            ),
            0.0,
        )
        self.assertEqual(
            runner.schedule_guard_flags(None), (True, True, "guardrails_missing")
        )
        self.assertEqual(
            runner.weekend_guard_flags({"no_weekend_holding": True}),
            (True, True),
        )


class HttpAndSizingTests(unittest.TestCase):
    def test_core_client_error_body_and_place_timeout(self) -> None:
        captured = {}

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return b'{"ok": true}'

        def fake_urlopen(_request, timeout=0):
            captured["timeout"] = timeout
            return Resp()

        with mock.patch.object(core_client.urllib.request, "urlopen", fake_urlopen):
            core_client.place({"x": 1})
        self.assertGreaterEqual(captured["timeout"], 40)

        err = urllib.error.HTTPError(
            "http://core/api/intents",
            422,
            "rejected",
            {},
            io.BytesIO(b'{"state":"rejected","reason":"risk:max-positions"}'),
        )
        with (
            mock.patch.object(core_client.urllib.request, "urlopen", side_effect=err),
            self.assertRaises(urllib.error.HTTPError) as ctx,
        ):
            core_client.place({"x": 1})
        self.assertEqual(ctx.exception.core_payload["reason"], "risk:max-positions")
        detail, payload = core_client.http_error_info(ctx.exception)
        self.assertIn("max-positions", detail)
        self.assertEqual(payload["state"], "rejected")

    def test_sizing_matches_core_standard_cent_and_volume_max(self) -> None:
        standard = runner.position_size(10_000, 0.25, 50, 0.01, 0.01, 0.01, 0.01)
        self.assertAlmostEqual(standard, 0.5, places=8)
        self.assertAlmostEqual(
            runner.position_size(10_000, 0.25, 50, 0.01, 0.01, 0.01, 0.01, 0.2),
            0.2,
            places=8,
        )
        cent = runner.position_size(1_500, 1.0, 300, 0.01, 0.01, 0.01, 0.01)
        self.assertAlmostEqual(cent, 0.05, places=8)
        self.assertEqual(
            runner.position_size(float("nan"), 0.25, 50, 0.01, 0.01, 0.01, 0.01),
            0.0,
        )
        self.assertEqual(
            runner.position_size(
                10_000, 0.25, 50, 0.01, 0.01, 0.01, 0.01, float("inf")
            ),
            0.0,
        )

    def test_build_intent_caps_volume_and_rejects_excess_effective_risk(self) -> None:
        ws = {"symbol": "BTCUSDm", "target_rr": 2.0, "params": {}}
        current = {"live_workspace_id": 1, "equity": 10_000.0}
        tick = {"bid": 100.0, "ask": 100.01}
        strat = _FixedStrategy()
        symbol = _symbol(volume_max=0.2)
        intent = runner.build_intent(
            ws,
            current,
            symbol,
            tick,
            strat,
            50.0,
            1,
            1,
            100.0,
            0.25,
            max_risk_pct=0.5,
        )
        self.assertIsNotNone(intent)
        self.assertEqual(intent["volume"], 0.2)

        risky_symbol = _symbol(
            tick_value=1.0,
            volume_min=0.1,
            volume_step=0.01,
            volume_max=0.0,
        )
        risky = runner.build_intent(
            ws,
            {"live_workspace_id": 1, "equity": 100.0},
            risky_symbol,
            tick,
            strat,
            5.0,
            1,
            1,
            100.0,
            0.25,
            max_risk_pct=0.5,
        )
        self.assertIsNone(risky)

    def test_build_intent_rejects_rounded_stop_equal_to_entry(self) -> None:
        ws = {"symbol": "BTCUSDm", "target_rr": 2.0, "params": {}}
        current = {"live_workspace_id": 1, "equity": 10_000.0}
        tick = {"bid": 100.0, "ask": 100.0}
        strat = _FixedStrategy()
        symbol = _symbol(digits=1)
        self.assertIsNone(
            runner.build_intent(
                ws,
                current,
                symbol,
                tick,
                strat,
                0.01,
                1,
                1,
                100.0,
                0.25,
                max_risk_pct=0.5,
            )
        )
        self.assertIsNone(
            runner.build_intent(
                ws,
                current,
                symbol,
                tick,
                strat,
                float("nan"),
                1,
                1,
                100.0,
                0.25,
                max_risk_pct=0.5,
            )
        )


class CostModelTests(unittest.TestCase):
    def test_live_costs_loads_spread_commission_and_swap_and_fails_closed(self) -> None:
        class Client:
            def price(self, _symbol):
                return {"bid": 99.9, "ask": 100.1}

            def symbol(self, _symbol):
                return _symbol_info()

        costs = simulation.live_costs(Client(), "XAUUSDm")
        self.assertAlmostEqual(costs.spread, 0.2, places=8)
        self.assertAlmostEqual(costs.commission, 0.5, places=8)
        self.assertAlmostEqual(costs.swap, round(0.25 * 10.0 * 1.0, 4), places=8)

        bad_clients = []

        class PriceFail(Client):
            def price(self, _symbol):
                raise OSError("offline")

        class SymbolFail(Client):
            def symbol(self, _symbol):
                raise KeyError("missing")

        class Crossed(Client):
            def price(self, _symbol):
                return {"bid": 101.0, "ask": 100.0}

        class BadSwap(Client):
            def symbol(self, _symbol):
                return _symbol_info(swap_long=float("nan"))

        bad_clients = [PriceFail(), SymbolFail(), Crossed(), BadSwap()]
        for client in bad_clients:
            with (
                self.subTest(client=type(client).__name__),
                self.assertRaises(simulation.CostsUnavailable),
            ):
                simulation.live_costs(client, "XAUUSDm")

    def test_optimizer_costs_and_news_coverage_fail_closed(self) -> None:
        fake_core = mock.Mock()
        fake_core.price.return_value = {"bid": 100.0, "ask": 100.1}
        fake_core.symbol.return_value = _symbol(commission=0.5, swap_long=2.0)
        with mock.patch.object(optimizer, "core_client", fake_core):
            costs = optimizer._costs_for("BTCUSDm")
        self.assertAlmostEqual(costs.spread, 0.1)
        self.assertAlmostEqual(costs.commission, 0.5)
        self.assertGreater(costs.swap, 0)

        bars = _bars(300)
        fake_core.news_coverage.return_value = False
        fake_core.news_events.side_effect = AssertionError("must check coverage first")
        with (
            mock.patch.object(optimizer, "core_client", fake_core),
            self.assertRaises(ValueError),
        ):
            optimizer._windows("BTCUSDm", bars, "M15")
        fake_core.news_coverage.return_value = True
        fake_core.news_events.side_effect = OSError("events down")
        with (
            mock.patch.object(optimizer, "core_client", fake_core),
            self.assertRaises(OSError),
        ):
            optimizer._windows("BTCUSDm", bars, "M15")

    def test_forward_records_failed_results_for_bad_data_and_costs(self) -> None:
        recorded: list[tuple] = []

        class Core:
            def __init__(self, rows, *, price_fail=False, macro_fail=False):
                self._rows = rows
                self._price_fail = price_fail
                self._macro_fail = macro_fail

            def record_replay_result(self, *args):
                recorded.append(args)
                return {"status": "failed"}

            def news_coverage(self, *_args):
                return True

            def replay_bars(self, *_args, **_kwargs):
                return self._rows

            def news_events(self, *_args):
                return []

            def macro_history(self, *_args, **_kwargs):
                if self._macro_fail:
                    raise OSError("macro offline")
                return []

            def price(self, _symbol):
                if self._price_fail:
                    raise OSError("quote offline")
                return {"bid": 100.0, "ask": 100.1}

            def symbol(self, _name):
                return _symbol()

        now = int(time.time())
        test = {
            "id": 21,
            "start_bar_ts": now - 3600,
            "window_end_ts": now + 100,
            "workspace": {
                "symbol": "BTCUSDm",
                "timeframe": "M15",
                "instrument": "BTCUSD",
                "strategy_family": "donchian-breakout",
                "params": {},
            },
            "profile": {},
        }
        forward._run_replay_test(test, Core([]))
        self.assertEqual(recorded[-1][4], "replay_bars_missing")
        self.assertTrue(recorded[-1][3])
        forward._run_replay_test(test, Core(_rows(2)))
        self.assertEqual(recorded[-1][4], "replay_bars_insufficient")
        forward._run_replay_test(test, Core(_rows(5), price_fail=True))
        self.assertIn("costs_unavailable", recorded[-1][4])
        macro_test = dict(test)
        macro_test["workspace"] = dict(test["workspace"])
        macro_test["workspace"]["params"] = {
            "regime_filter": {"macro_bias_mode": "filter_opposing"}
        }
        forward._run_replay_test(macro_test, Core(_rows(5), macro_fail=True))
        self.assertIn("macro_history_unavailable", recorded[-1][4])
        self.assertTrue(all(call[3] is True for call in recorded))

    def test_forward_paper_failure_records_empty_and_checks_coverage(self) -> None:
        paper_calls = []

        class Core:
            def __init__(self, rows, covered=True):
                self._rows = rows
                self._covered = covered

            def replay_bars(self, *_args, **_kwargs):
                return self._rows

            def news_coverage(self, *_args):
                return self._covered

            def news_events(self, *_args):
                return []

            def macro_history(self, *_args, **_kwargs):
                return []

            def record_paper_result(self, *args):
                paper_calls.append(args)
                return {}

        track = {
            "id": 5,
            "start_bar_ts": "2026-01-01T00:00:00+00:00",
            "initial_equity": 5_000.0,
            "workspace": {
                "symbol": "BTCUSDm",
                "timeframe": "M15",
                "instrument": "BTCUSD",
                "strategy_family": "donchian-breakout",
                "params": {},
            },
            "profile": {"max_risk_pct": 0.5},
        }
        start = int(datetime(2026, 1, 1, tzinfo=UTC).timestamp())
        forward._run_paper_track(track, Core([]))
        self.assertEqual(paper_calls[-1][0:3], (5, [], start))
        forward._run_paper_track(track, Core(_rows(3), covered=False))
        self.assertEqual(paper_calls[-1][1], [])
        self.assertEqual(paper_calls[-1][2], start)


def _symbol_info(**overrides) -> dict:
    base = {
        "tick_size": 0.01,
        "tick_value": 1.0,
        "commission": 0.5,
        "swap_long": -10.0,
        "swap_short": -5.0,
    }
    base.update(overrides)
    return base


class StrategyParityTests(unittest.TestCase):
    def test_signal_and_signals_parity_for_all_families(self) -> None:
        for family in ALL_FAMILIES:
            with self.subTest(family=family):
                bars = _bars(180)
                strategy = make_strategy({}, family)
                vector = strategy.signals(bars)
                self.assertEqual(len(vector), len(bars))
                for index in range(0, len(bars), 3):
                    self.assertEqual(
                        strategy.signal(bars[: index + 1]),
                        vector[index],
                        f"{family} mismatch at {index}",
                    )
                self.assertEqual(strategy.signal(bars), vector[-1])

    def test_ema_last_uses_full_history_and_matches_series(self) -> None:
        closes = [100.0 + math.sin(i / 7.0) + i * 0.01 for i in range(300)]
        self.assertEqual(ema_last(closes, 5), ema_series(closes, 5)[-1])
        self.assertEqual(ema_last(closes, 20), ema_series(closes, 20)[-1])

    def test_weekly_sniper_and_dvz_ema_parity_long_history(self) -> None:
        bars = _bars(320)
        for family, params in (
            ("weekly-sniper", {"trend_ema": 100, "fast_ema": 10, "rsi_period": 7}),
            ("dv-zscore-regime", {"ema_period": 10}),
        ):
            with self.subTest(family=family):
                strategy = make_strategy(params, family)
                vector = strategy.signals(bars)
                for index in (120, 250, len(bars) - 1):
                    self.assertEqual(strategy.signal(bars[: index + 1]), vector[index])

    def test_technical_basic_obv_rolling_window_matches_reference(self) -> None:
        params = {
            "ema_fast": 2,
            "ema_slow": 5,
            "adx_period": 2,
            "adx_threshold": 0.0,
            "bb_window": 3,
            "bb_std": 100.0,
            "rsi_period": 2,
            "rsi_oversold": 30.0,
            "rsi_overbought": 70.0,
            "obv_ma_period": 3,
            "volume_filter": True,
        }
        bars: list[Bar] = []
        price = 100.0
        for index in range(20):
            open_ = price
            if index < 14:
                close = price + 0.5
                volume = 10
            elif index == 14:
                close = price - 0.01
                volume = 10_000
            else:
                close = price + 0.3
                volume = 10
            bars.append(
                Bar(
                    index * 900,
                    open_,
                    max(open_, close) + 0.1,
                    min(open_, close) - 0.1,
                    close,
                    volume,
                )
            )
            price = close
        strategy = make_strategy(params, "technical-basic")
        vector = strategy.signals(bars)
        obv = obv_series([bar.close for bar in bars], [bar.volume for bar in bars])
        self.assertEqual(vector[14], 0)
        self.assertLessEqual(obv[14], sum(obv[12:15]) / 3)
        self.assertEqual(vector[16], 1)
        self.assertGreater(obv[16], sum(obv[14:17]) / 3)
        self.assertEqual(strategy.signal(bars[:17]), vector[16])


class MacroWfoTests(unittest.TestCase):
    def test_engine_macro_missing_or_stale_fails_closed(self) -> None:
        bars = [
            Bar(0, 100, 101, 99, 100),
            Bar(1, 100, 101, 99, 100),
            Bar(2, 100, 105, 99.5, 104),
            Bar(3, 104, 106, 103, 105),
        ]
        strategy = _FixedStrategy()
        with self.assertRaises(ValueError):
            run(
                bars,
                strategy,
                Costs(),
                macro_bias_mode="filter_opposing",
                macro_bias_series=None,
            )
        with self.assertRaises(ValueError):
            run(
                bars,
                strategy,
                Costs(),
                macro_bias_mode="filter_opposing",
                macro_bias_series=[None] * 4,
            )
        stale = [{"directional_bias": -0.9, "confidence": 0.9, "stale": True}] * 4
        result = run(
            bars,
            strategy,
            Costs(),
            macro_bias_mode="filter_opposing",
            macro_bias_series=stale,
            macro_bias_threshold=0.25,
        )
        self.assertEqual(len(result.trades), 0)

    def test_shared_macro_confidence_threshold(self) -> None:
        self.assertEqual(MACRO_MIN_CONFIDENCE, 0.35)
        low = {"directional_bias": -0.8, "confidence": 0.34, "stale": False}
        high = {"directional_bias": -0.8, "confidence": 0.36, "stale": False}
        self.assertFalse(macro_opposes(1, low, 0.25))
        self.assertTrue(macro_opposes(1, high, 0.25))
        self.assertEqual(
            runner.apply_macro_bias_filter(1, low, "filter_opposing", 0.25)[0], 1
        )
        self.assertEqual(
            runner.apply_macro_bias_filter(1, high, "filter_opposing", 0.25)[0], 0
        )

    def test_wfo_fails_closed_on_missing_or_partial_macro_history(self) -> None:
        bars = _bars(400)
        with self.assertRaises(ValueError):
            walk_forward(
                bars,
                lambda: make_strategy({}, "donchian-breakout"),
                Costs(),
                family="donchian-breakout",
                params={},
                macro_bias_mode="filter_opposing",
                macro_bias_series=None,
            )
        with self.assertRaises(ValueError):
            walk_forward(
                bars,
                lambda: make_strategy({}, "donchian-breakout"),
                Costs(),
                family="donchian-breakout",
                params={},
                macro_bias_mode="filter_opposing",
                macro_bias_series=[None] * len(bars),
            )
        partial = [None] * len(bars)
        partial[0] = {
            "directional_bias": 0.0,
            "confidence": 0.9,
            "stale": False,
        }
        with self.assertRaises(ValueError):
            walk_forward(
                bars,
                lambda: make_strategy({}, "donchian-breakout"),
                Costs(),
                family="donchian-breakout",
                params={},
                macro_bias_mode="filter_opposing",
                macro_bias_series=partial,
            )

    def test_wfo_forwards_same_guardrails_news_and_schedule_callbacks(self) -> None:
        bars = _bars(400)
        captured = []

        def fake_run(*args, **kwargs):
            captured.append(kwargs)
            return Result()

        profile = {
            "max_risk_pct": 0.5,
            "daily_dd_pct": 3.0,
            "weekly_dd_pct": 8.0,
            "kill_dd_pct": 20.0,
            "no_weekend_holding": True,
            "no_overnight_holding": False,
        }
        news_windows = [(1_700_000_000, 1_700_003_600)]

        def block_entry(_ts):
            return True

        def force_exit(_ts):
            return True

        with mock.patch.object(wfo_module, "run", side_effect=fake_run):
            walk_forward(
                bars,
                lambda: make_strategy({}, "donchian-breakout"),
                Costs(),
                family="donchian-breakout",
                params={},
                folds=4,
                guardrails=profile,
                news_windows=news_windows,
                block_entry_fn=block_entry,
                force_exit_fn=force_exit,
            )
        self.assertTrue(captured)
        for kwargs in captured:
            self.assertEqual(kwargs["guardrails"], profile)
            self.assertEqual(kwargs["news_windows"], news_windows)
            self.assertIs(kwargs["block_entry_fn"], block_entry)
            self.assertIs(kwargs["force_exit_fn"], force_exit)


class NewsTests(unittest.TestCase):
    def test_events_now_seed_calendar_is_cached_on_feed_failure(self) -> None:
        seed = [
            {
                "name": "CPI",
                "at": "2026-01-01T00:00:00+00:00",
                "tier": 1,
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            seed_path = Path(tmp) / "calendar.json"
            seed_path.write_text(json.dumps(seed), encoding="utf-8")
            cache_path = Path(tmp) / "calendar.live.json"
            saved = (
                news_service._cache_loaded,
                news_service._cache_events,
                news_service._next_refresh_at,
                news_service.CALENDAR,
                news_service.CALENDAR_CACHE,
                news_service.SOURCE,
            )
            news_service._cache_loaded = False
            news_service._cache_events = []
            news_service._next_refresh_at = 0.0
            news_service.CALENDAR = str(seed_path)
            news_service.CALENDAR_CACHE = str(cache_path)
            news_service.SOURCE = "forexfactory"
            try:
                with (
                    mock.patch.object(
                        news_service, "fetch_feed", side_effect=OSError("offline")
                    ) as feed,
                    mock.patch.object(news_service.time, "time", return_value=1000.0),
                ):
                    first = news_service.events_now()
                    second = news_service.events_now()
                self.assertEqual(len(first), 1)
                self.assertEqual([event.name for event in first], ["CPI"])
                self.assertEqual(second, first)
                self.assertEqual(feed.call_count, 1)
            finally:
                (
                    news_service._cache_loaded,
                    news_service._cache_events,
                    news_service._next_refresh_at,
                    news_service.CALENDAR,
                    news_service.CALENDAR_CACHE,
                    news_service.SOURCE,
                ) = saved

    def test_news_volatility_extension_ignores_forming_boundary_bar(self) -> None:
        bars = [
            Bar(
                ts=i * 900,
                open=100.0,
                high=100.5,
                low=99.5,
                close=100.0,
                volume=10,
            )
            for i in range(24)
        ]
        bars.append(
            Bar(
                ts=24 * 900,
                open=100.0,
                high=500.0,
                low=1.0,
                close=300.0,
                volume=10,
            )
        )
        spawn_forming = 20_200
        windows = simulation.news_blackout_windows(
            [{"ts": spawn_forming, "tier": 1}], bars
        )
        self.assertEqual(windows[0][1], spawn_forming + simulation.COOLDOWN)
        closed_boundary = 20_700
        extended = simulation.news_blackout_windows(
            [{"ts": closed_boundary, "tier": 1}], bars
        )
        self.assertEqual(
            extended[0][1],
            closed_boundary + simulation.COOLDOWN + simulation.TIER1_VOL_EXTRA,
        )


class PositionManagementTests(unittest.TestCase):
    def _bars(self) -> list[Bar]:
        return [
            Bar(
                ts=1_700_000_000 + i * 900,
                open=90000 + i * 200,
                high=90300 + i * 200,
                low=89900 + i * 200,
                close=90200 + i * 200,
            )
            for i in range(10)
        ]

    class _Client:
        def __init__(self, positions, *, symbol_fail=False, close_fail=False):
            self._positions = positions
            self._symbol_fail = symbol_fail
            self._close_fail = close_fail
            self.closed: list[str] = []
            self.modified: list[tuple] = []

        def positions(self):
            return self._positions

        def symbol(self, _name):
            if self._symbol_fail:
                raise OSError("symbol offline")
            return {"digits": 2, "tick_size": 0.01}

        def close_position(self, ticket):
            if self._close_fail:
                raise OSError("close failed")
            self.closed.append(str(ticket))

        def modify_position(self, ticket, sl=None, tp=None):
            self.modified.append((str(ticket), sl, tp))
            return {}

    def test_missing_or_bad_opened_at_blocks_reverse_but_triggers_max_hold(
        self,
    ) -> None:
        bars = self._bars()
        strat = make_strategy({"exit": {"exit_on_reverse": True}}, "donchian-breakout")
        for opened_at in (None, "", "not-a-date", "2999-01-01T00:00:00Z"):
            position = {
                "ticket": "77",
                "symbol": "BTCUSDm",
                "type": 0,
                "price_open": 90_000.0,
                "sl": 89_000.0,
                "opened_at": opened_at,
            }
            client = self._Client([position])
            moved = runner.manage_open_positions(
                client,
                {"symbol": "BTCUSDm", "timeframe": "M15"},
                strat,
                bars,
                {},
                signal=-1,
                now_ts=1_700_001_000,
            )
            self.assertEqual(client.closed, [], opened_at)
            self.assertEqual(moved, 0)

        hold_strat = make_strategy(
            {"exit": {"max_hold_bars": 2, "exit_on_reverse": False}},
            "donchian-breakout",
        )
        for opened_at in (None, "bad-date"):
            position = {
                "ticket": "88",
                "symbol": "BTCUSDm",
                "type": 0,
                "price_open": 90_000.0,
                "sl": 89_000.0,
                "opened_at": opened_at,
            }
            client = self._Client([position])
            moved = runner.manage_open_positions(
                client,
                {"symbol": "BTCUSDm", "timeframe": "M15"},
                hold_strat,
                bars,
                {},
                signal=0,
                now_ts=1_700_001_000,
            )
            self.assertEqual(client.closed, ["88"])
            self.assertEqual(moved, 1)

    def test_symbol_failure_does_not_block_deterministic_exit(self) -> None:
        bars = self._bars()
        strat = make_strategy({"exit": {"exit_on_reverse": True}}, "donchian-breakout")
        position = {
            "ticket": "99",
            "symbol": "BTCUSDm",
            "type": 0,
            "price_open": 90_000.0,
            "sl": 89_000.0,
            "opened_at": "2023-11-14T22:00:00Z",
        }
        client = self._Client([position], symbol_fail=True)
        moved = runner.manage_open_positions(
            client,
            {"symbol": "BTCUSDm", "timeframe": "M15"},
            strat,
            bars,
            {},
            signal=-1,
            now_ts=1_700_001_000,
        )
        self.assertEqual(client.closed, ["99"])
        self.assertEqual(moved, 1)

    def test_per_position_errors_do_not_block_other_positions(self) -> None:
        bars = self._bars()
        strat = make_strategy({"exit": {"exit_on_reverse": True}}, "donchian-breakout")
        first = {"ticket": "1", "symbol": "BTCUSDm", "type": 0, "opened_at": None}
        second = {
            "ticket": "2",
            "symbol": "BTCUSDm",
            "type": 1,
            "price_open": 90_000.0,
            "sl": 91_000.0,
            "opened_at": "2023-11-14T22:00:00Z",
        }
        client = self._Client([first, second], close_fail=False)
        moved = runner.manage_open_positions(
            client,
            {"symbol": "BTCUSDm", "timeframe": "M15"},
            strat,
            bars,
            {},
            signal=1,
            now_ts=1_700_001_000,
        )
        self.assertEqual(client.closed, ["2"])
        self.assertEqual(moved, 1)


class SessionAndWorkerTests(unittest.TestCase):
    def test_runner_session_parse_matches_engine_fail_closed(self) -> None:
        ts = 1_700_000_000
        self.assertFalse(runner.in_utc_session(ts, "25:00", "02:00"))
        self.assertFalse(runner.in_utc_session(ts, "bad", "02:00"))
        self.assertTrue(runner.in_utc_session(ts, "00:00", "00:00"))
        with self.assertRaises(ValueError):
            run(
                _bars(4),
                make_strategy({}, "donchian-breakout"),
                Costs(),
                session_start_utc="25:00",
            )

    def test_pre_alert_requires_open_session(self) -> None:
        now = int(time.time())
        last_ts = now - 1740
        rows = _runner_rows(60, last_ts)
        forming_ts = last_ts + 900
        forming = rows + [
            {
                "ts": forming_ts,
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.5,
                "volume": 100,
            }
        ]

        def bars_fn(_symbol, _timeframe, _limit, include_forming=False):
            return forming if include_forming else rows

        class PreStrat(_FixedStrategy):
            def signal(self, bars):
                return 0 if len(bars) == 60 else 1

        minute = (forming_ts % 86400) // 60
        closed_start = (minute + 240) % 1440
        closed_window = f"{closed_start // 60:02d}:{closed_start % 60:02d}"
        closed_end_min = (closed_start + 1) % 1440
        closed_end = f"{closed_end_min // 60:02d}:{closed_end_min % 60:02d}"
        closed_ws = _runner_workspace(
            session_start_utc=closed_window, session_end_utc=closed_end
        )
        place, _, _ = _run_runner(
            settings=_runner_settings(execution_mode="assist"),
            workspace=closed_ws,
            bars_fn=bars_fn,
            strategy=PreStrat(),
        )
        self.assertEqual(place.call_count, 0)
        with (
            mock.patch.object(runner.core_client, "enqueue_notification") as notify,
            mock.patch.object(
                runner.core_client,
                "state",
                return_value={
                    "halted": False,
                    "live_workspace_id": 1,
                    "open_positions": 0,
                    "allow_live": True,
                    "equity": 10_000.0,
                },
            ),
            mock.patch.object(runner.core_client, "workspace", return_value=closed_ws),
            mock.patch.object(
                runner.core_client,
                "settings",
                return_value=_runner_settings(execution_mode="assist"),
            ),
            mock.patch.object(runner.core_client, "bars", side_effect=bars_fn),
            mock.patch.object(runner.core_client, "symbol", return_value=_symbol()),
            mock.patch.object(
                runner.core_client, "price", return_value={"bid": 100.0, "ask": 100.01}
            ),
            mock.patch.object(
                runner.core_client,
                "whatsapp_runtime",
                return_value={"verified": True, "lead_seconds": 300},
            ),
            mock.patch.object(runner.postmortem, "review", return_value=0),
            mock.patch.object(
                runner.rsi, "evaluate_rsi_trigger", return_value={"pending": False}
            ),
            mock.patch.object(runner, "make_strategy", return_value=PreStrat()),
            mock.patch.object(runner, "_wait", return_value=True),
            redirect_stdout(io.StringIO()),
        ):
            runner.main(stop_event=None)
        self.assertEqual(notify.call_count, 0)

        open_start = (minute - 1) % 1440
        open_end = (minute + 2) % 1440
        open_ws = _runner_workspace(
            session_start_utc=f"{open_start // 60:02d}:{open_start % 60:02d}",
            session_end_utc=f"{open_end // 60:02d}:{open_end % 60:02d}",
        )
        with (
            mock.patch.object(
                runner.core_client, "enqueue_notification", return_value={}
            ) as notify,
            mock.patch.object(
                runner.core_client,
                "state",
                return_value={
                    "halted": False,
                    "live_workspace_id": 1,
                    "open_positions": 0,
                    "allow_live": True,
                    "equity": 10_000.0,
                },
            ),
            mock.patch.object(runner.core_client, "workspace", return_value=open_ws),
            mock.patch.object(
                runner.core_client,
                "settings",
                return_value=_runner_settings(execution_mode="assist"),
            ),
            mock.patch.object(runner.core_client, "bars", side_effect=bars_fn),
            mock.patch.object(runner.core_client, "symbol", return_value=_symbol()),
            mock.patch.object(
                runner.core_client, "price", return_value={"bid": 100.0, "ask": 100.01}
            ),
            mock.patch.object(
                runner.core_client,
                "whatsapp_runtime",
                return_value={"verified": True, "lead_seconds": 300},
            ),
            mock.patch.object(runner.postmortem, "review", return_value=0),
            mock.patch.object(
                runner.rsi, "evaluate_rsi_trigger", return_value={"pending": False}
            ),
            mock.patch.object(runner, "make_strategy", return_value=PreStrat()),
            mock.patch.object(runner, "_wait", return_value=True),
            redirect_stdout(io.StringIO()),
        ):
            runner.main(stop_event=None)
        self.assertEqual(notify.call_count, 1)
        self.assertEqual(notify.call_args.args[0], "pre_alert")


class InputValidationTests(unittest.TestCase):
    def test_engine_and_spec_reject_non_finite_inputs(self) -> None:
        bars = _bars(20)
        strategy = _FixedStrategy()
        bad_equity = [math.nan, math.inf, -1.0, 1e308]
        for equity in bad_equity:
            with self.subTest(equity=equity), self.assertRaises(ValueError):
                run(
                    bars,
                    strategy,
                    Costs(),
                    initial_equity=equity,
                    risk_pct=100.0,
                )
        with self.assertRaises(ValueError):
            run(bars, strategy, Costs(spread=math.nan))
        with self.assertRaises(ValueError):
            run(bars, strategy, Costs(commission=-1.0))
        with self.assertRaises(ValueError):
            run(
                bars,
                make_strategy({"exit": {"trail_atr": math.nan}}, "mean-reversion"),
                Costs(),
            )
        for bad_params in (
            {"exit": {"stop_atr": float("nan")}},
            {"exit": {"reward_ratio": float("inf")}},
            {"schema_version": float("nan")},
            {"entry": {"period": float("inf")}},
            {"max_trades_per_day": float("inf")},
        ):
            with (
                self.subTest(params=bad_params),
                self.assertRaises((ValueError, TypeError)),
            ):
                parse_strategy_spec(bad_params, "mean-reversion")
        with self.assertRaises((ValueError, TypeError)):
            parse_strategy_spec([], "mean-reversion")

    def test_worker_loops_survive_type_and_arithmetic_errors(self) -> None:
        with (
            mock.patch.object(
                runner.core_client,
                "state",
                return_value={
                    "halted": False,
                    "live_workspace_id": 1,
                    "open_positions": 0,
                },
            ),
            mock.patch.object(
                runner.core_client,
                "workspace",
                return_value=_runner_workspace(),
            ),
            mock.patch.object(
                runner.core_client, "settings", side_effect=OverflowError("huge")
            ),
            mock.patch.object(runner.postmortem, "review", return_value=0),
            mock.patch.object(
                runner.rsi, "evaluate_rsi_trigger", return_value={"pending": False}
            ),
            mock.patch.object(runner, "_wait", return_value=True),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(runner.main(stop_event=None), 0)

        with (
            mock.patch.object(
                optimizer, "poll_once", side_effect=TypeError("bad config")
            ),
            mock.patch.object(optimizer.time, "sleep", return_value=None),
            redirect_stdout(io.StringIO()),
        ):
            started = threading.Event()
            stop_opt = threading.Event()

            def heartbeat():
                started.set()
                stop_opt.set()

            self.assertEqual(
                optimizer.main(stop_event=stop_opt, on_heartbeat=heartbeat), 0
            )
            self.assertTrue(started.is_set())


class RsiGateValidationTests(unittest.TestCase):
    def _payload(self, **overrides) -> dict:
        payload = {
            "family": "mean-reversion",
            "params": {},
            "hypothesis": "mean reversion edge",
            "invalidation": "OOS expectancy < 0",
            "evidence_anchors": ["kc_test"],
            "risk_audit_verdict": "PASS",
            "instrument": "BTCUSD",
            "symbol": "BTCUSDm",
            "timeframe": "M15",
            "workspace": {
                "id": 1,
                "instrument": "BTCUSD",
                "symbol": "BTCUSDm",
                "timeframe": "M15",
                "session_start_utc": "00:00",
                "session_end_utc": "23:59",
                "target_wr": 60.0,
                "target_rr": 2.0,
                "daily_dd_pct": 3.0,
                "strategy_family": "mean-reversion",
                "params": {},
            },
        }
        payload.update(overrides)
        return payload

    def test_folds_min_oos_and_n_trials_cannot_be_lowered(self) -> None:
        class MinimalClient:
            def __init__(self):
                self.cycles = [
                    {
                        "instrument": "BTCUSD",
                        "timeframe": "M15",
                        "live_workspace_id": 1,
                    }
                    for _ in range(3)
                ]

            def rsi_cycles(self):
                return self.cycles

            def slots(self):
                return []

        client = MinimalClient()
        with self.assertRaises(ValueError):
            propose_draft_via_gate(client, self._payload(folds=3))
        with self.assertRaises(ValueError):
            propose_draft_via_gate(client, self._payload(min_oos_trades=9))
        with self.assertRaises(ValueError):
            propose_draft_via_gate(client, self._payload(n_trials=2))
        with self.assertRaises(ValueError):
            propose_draft_via_gate(client, self._payload(folds=21))
        with self.assertRaises(ValueError):
            propose_draft_via_gate(client, self._payload(folds=float("nan")))

    def test_gate_fails_closed_on_missing_macro_history(self) -> None:
        class GateClient:
            def rsi_cycles(self):
                return []

            def slots(self):
                return []

            def research_bars(self, *_args):
                return _rows(500)

            def price(self, _symbol):
                return {"bid": 1000.0, "ask": 1000.1}

            def symbol(self, _name):
                return _symbol()

            def settings(self):
                return {
                    "profile": "standard",
                    "max_risk_pct": 0.5,
                    "daily_dd_pct": 3.0,
                    "weekly_dd_pct": 8.0,
                    "kill_dd_pct": 20.0,
                    "max_positions": 1,
                    "max_consec_losses": 0,
                    "dd_mode": "trailing",
                    "no_weekend_holding": False,
                    "no_overnight_holding": False,
                }

            def news_coverage(self, *_args):
                return True

            def news_events(self, *_args):
                return []

            def macro_history(self, *_args, **_kwargs):
                return []

            def record_rsi_cycle(self, _row):
                return {}

        params = {
            "schema_version": 2,
            "regime_filter": {"macro_bias_mode": "filter_opposing"},
            "exit": {"stop_atr": 1.5, "reward_ratio": 2.0},
        }
        result = propose_draft_via_gate(GateClient(), self._payload(params=params))
        self.assertFalse(result["promoted"])
        self.assertTrue(any("macro_history" in reason for reason in result["reasons"]))

    def test_gate_forwards_profile_news_and_schedule_to_wfo(self) -> None:
        rows = _rows(300)
        first_ts = rows[0]["ts"]
        last_ts = rows[-1]["ts"]
        snapshot = {
            "computed_at": datetime.fromtimestamp(first_ts, tz=UTC).isoformat(),
            "valid_until": datetime.fromtimestamp(last_ts + 900, tz=UTC).isoformat(),
            "directional_bias": 0.0,
            "confidence": 0.9,
        }

        class GateClient:
            def rsi_cycles(self):
                return []

            def slots(self):
                return []

            def research_bars(self, *_args):
                return rows

            def price(self, _name):
                return {"bid": 1000.0, "ask": 1000.1}

            def symbol(self, _name):
                return _symbol()

            def settings(self):
                return {
                    "profile": "standard",
                    "max_risk_pct": 0.5,
                    "daily_dd_pct": 3.0,
                    "weekly_dd_pct": 8.0,
                    "kill_dd_pct": 20.0,
                    "max_positions": 1,
                    "max_consec_losses": 0,
                    "dd_mode": "trailing",
                    "no_weekend_holding": True,
                    "no_overnight_holding": False,
                }

            def news_coverage(self, *_args):
                return True

            def news_events(self, *_args):
                return []

            def macro_history(self, *_args, **_kwargs):
                return [snapshot]

            def record_rsi_cycle(self, _row):
                return {}

            def trades(self, *_args, **_kwargs):
                return []

        params = {
            "schema_version": 2,
            "regime_filter": {"macro_bias_mode": "filter_opposing"},
            "exit": {"stop_atr": 1.5, "reward_ratio": 2.0},
        }
        calls = []

        def fake_walk_forward(bars, factory, costs, **kwargs):
            calls.append((len(bars), kwargs))
            return WFOResult(total_oos_n=0)

        with mock.patch.object(
            rsi_orchestrator, "walk_forward", side_effect=fake_walk_forward
        ):
            result = propose_draft_via_gate(GateClient(), self._payload(params=params))
        self.assertFalse(result["promoted"])
        self.assertEqual(len(calls), 2)
        candidate, live = calls
        for _count, kwargs in calls:
            self.assertEqual(kwargs["guardrails"]["max_risk_pct"], 0.5)
            self.assertEqual(kwargs["news_windows"], [])
            self.assertTrue(callable(kwargs["block_entry_fn"]))
            self.assertTrue(callable(kwargs["force_exit_fn"]))
            self.assertGreater(kwargs["risk_pct"], 0)
        self.assertEqual(candidate[1]["macro_bias_mode"], "filter_opposing")
        self.assertEqual(len(candidate[1]["macro_bias_series"]), 300)
        self.assertTrue(
            all(item is not None for item in candidate[1]["macro_bias_series"])
        )
        self.assertIsNone(live[1]["macro_bias_series"])


class AppWfoFailureTests(unittest.TestCase):
    def test_app_wfo_fails_closed_on_missing_macro_and_coverage(self) -> None:
        rows = _rows(300)
        params = {
            "schema_version": 2,
            "regime_filter": {"macro_bias_mode": "filter_opposing"},
            "exit": {"stop_atr": 1.5, "reward_ratio": 2.0},
        }
        settings = {
            "profile": "standard",
            "max_risk_pct": 0.5,
            "daily_dd_pct": 3.0,
            "weekly_dd_pct": 8.0,
            "kill_dd_pct": 20.0,
            "max_positions": 1,
            "max_consec_losses": 0,
            "dd_mode": "trailing",
            "no_weekend_holding": False,
            "no_overnight_holding": False,
        }
        with (
            mock.patch.object(app.core_client, "research_bars", return_value=rows),
            mock.patch.object(
                app.core_client, "price", return_value={"bid": 1000.0, "ask": 1000.1}
            ),
            mock.patch.object(app.core_client, "symbol", return_value=_symbol()),
            mock.patch.object(app.core_client, "settings", return_value=settings),
            mock.patch.object(app.core_client, "news_coverage", return_value=True),
            mock.patch.object(app.core_client, "news_events", return_value=[]),
            mock.patch.object(app.core_client, "macro_history", return_value=[]),
        ):
            result = app.backtest_wfo(
                {
                    "symbol": "BTCUSDm",
                    "family": "mean-reversion",
                    "params": params,
                    "folds": 4,
                    "n_trials": 2,
                }
            )
        self.assertFalse(result["gate_passed"])
        self.assertTrue(
            any("macro_history" in reason for reason in result["gate_reasons"])
        )

        with (
            mock.patch.object(app.core_client, "research_bars", return_value=rows),
            mock.patch.object(
                app.core_client, "price", return_value={"bid": 1000.0, "ask": 1000.1}
            ),
            mock.patch.object(app.core_client, "symbol", return_value=_symbol()),
            mock.patch.object(app.core_client, "settings", return_value=settings),
            mock.patch.object(app.core_client, "news_coverage", return_value=False),
            mock.patch.object(app.core_client, "macro_history", return_value=[]),
        ):
            result = app.backtest_wfo(
                {
                    "symbol": "BTCUSDm",
                    "family": "mean-reversion",
                    "params": params,
                    "folds": 4,
                    "n_trials": 2,
                }
            )
        self.assertFalse(result["gate_passed"])
        self.assertIn("news_calendar_coverage_missing", result["gate_reasons"])


class BacktestEdgeTests(unittest.TestCase):
    def test_app_backtest_handles_50_to_52_bars(self) -> None:
        for count in (50, 52):
            with self.subTest(count=count):
                with (
                    mock.patch.object(
                        app.core_client, "research_bars", return_value=_rows(count)
                    ),
                    mock.patch.object(
                        app.core_client,
                        "price",
                        return_value={"bid": 100.0, "ask": 100.1},
                    ),
                    mock.patch.object(
                        app.core_client, "symbol", return_value=_symbol()
                    ),
                ):
                    result = app.backtest(
                        {
                            "symbol": "BTCUSDm",
                            "family": "donchian-breakout",
                            "params": {},
                            "limit": count,
                        }
                    )
                self.assertEqual(result["bars"], count)
                self.assertIn("out_of_sample", result)

    def test_backtest_cli_zero_variance_t_stat_and_split_validation(self) -> None:
        self.assertEqual(backtest_cli.t_stat([1.0, 1.0, 1.0]), 0.0)
        rows = [
            {
                "ts": 1_700_000_000 + i * 900,
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
            }
            for i in range(200)
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bars.json"
            path.write_text(json.dumps(rows), encoding="utf-8")
            self.assertEqual(backtest_cli.main([str(path), "--split", "0.999"]), 1)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(backtest_cli.main([str(path)]), 0)


if __name__ == "__main__":
    unittest.main()


class WfoFailureReasonGateTests(unittest.TestCase):
    def test_fold_failure_reason_rejects_gate(self) -> None:
        from backtest.wfo import WFOResult, evaluate_wfo_gate

        res = WFOResult(
            total_oos_n=50,
            oos_expectancy_r=1.0,
            oos_profit_factor=2.0,
            oos_max_dd_r=1.0,
            positive_fold_ratio=1.0,
            failure_reason="fold 1: account_kill_dd_breach",
        )
        passed, reasons = evaluate_wfo_gate(res)
        if passed or not any("fold_failure" in reason for reason in reasons):
            raise AssertionError((passed, reasons))
