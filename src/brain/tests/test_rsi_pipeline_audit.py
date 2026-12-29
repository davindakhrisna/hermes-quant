"""Regression tests for the RSI strategy pipeline audit fixes."""

from __future__ import annotations

import io
import unittest
import urllib.error
from contextlib import redirect_stdout
from unittest import mock

import app
import optimizer
from backtest.wfo import WFOResult
from engine import Bar
from rsi import build_market_snapshot, evaluate_rsi_trigger
from rsi import orchestrator as rsi_orchestrator
from rsi.orchestrator import _historical_rsi_packet, propose_draft_via_gate
from strategies.families import apply_regime_filter
from strategies.spec import RegimeFilterSpec, parse_strategy_spec
from strategy import make_strategy
from tests.test_brain_audit_fixes import _rows, _symbol


class RegimeFilterEnforcementTests(unittest.TestCase):
    def _params(self, family: str, entry: dict, **regime_filter) -> dict:
        params = {
            "schema_version": 2,
            "entry": entry,
            "exit": {"stop_atr": 1.5, "reward_ratio": 2.0},
        }
        if regime_filter:
            params["regime_filter"] = regime_filter
        return params

    def test_regime_filter_blocks_signals_for_families_without_native_filter(
        self,
    ) -> None:
        bars = [
            Bar(
                ts=r["ts"],
                open=r["open"],
                high=r["high"],
                low=r["low"],
                close=r["close"],
                volume=r["volume"],
            )
            for r in _rows(220)
        ]
        cases = {
            "donchian-breakout": {"lookback": 5},
            "mean-reversion": {"period": 5, "z_entry": 0.5},
            "scalp-momentum": {"fast": 3, "slow": 8},
        }
        for family, entry in cases.items():
            with self.subTest(family=family):
                base = make_strategy(self._params(family, entry), family)
                blocked = make_strategy(
                    self._params(
                        family,
                        entry,
                        vsi_enabled=True,
                        block_regimes=[
                            "low_vol_freeze",
                            "normal",
                            "overheated",
                            "extreme_panic",
                        ],
                    ),
                    family,
                )
                base_signals = base.signals(bars)
                blocked_signals = blocked.signals(bars)
                self.assertGreater(sum(1 for s in base_signals if s), 0)
                self.assertLess(
                    sum(1 for s in blocked_signals if s),
                    sum(1 for s in base_signals if s),
                )
        weekly = make_strategy(
            self._params(
                "weekly-sniper",
                {"trend_ema": 20, "fast_ema": 5, "rsi_period": 3},
                vsi_enabled=True,
                block_regimes=["extreme_panic"],
            ),
            "weekly-sniper",
        )
        self.assertTrue(weekly.regime_filter.vsi_enabled)

    def test_panic_decel_required_is_enforced_by_shared_filter(self) -> None:
        class _Bars:
            ts = 0
            open = high = low = close = 1.0
            volume = 1

        bars = [_Bars() for _ in range(3)]
        state = {
            "valid": [True, True, True],
            "z_score": [0.0, 0.0, 0.0],
            "threshold": [1.0, 1.0, 1.0],
            "regime": ["overheated", "overheated", "overheated"],
            "gap_breaker": [False, False, False],
            "decel_long": [True, False, False],
            "decel_short": [False, False, False],
        }
        spec = RegimeFilterSpec(
            vsi_enabled=True,
            block_regimes=("extreme_panic",),
            panic_decel_required=True,
        )
        with mock.patch("strategies.families.dvz_series", return_value=state):
            filtered = apply_regime_filter([1, 1, -1], bars, spec)
        self.assertEqual(filtered, [1, 0, 0])
        lenient = RegimeFilterSpec(
            vsi_enabled=True,
            block_regimes=("extreme_panic",),
            panic_decel_required=False,
        )
        with mock.patch("strategies.families.dvz_series", return_value=state):
            unfiltered = apply_regime_filter([1, 1, -1], bars, lenient)
        self.assertEqual(unfiltered, [1, 1, -1])

    def test_parse_strategy_spec_rejects_invalid_block_regimes(self) -> None:
        with self.assertRaises(ValueError):
            parse_strategy_spec(
                {
                    "schema_version": 2,
                    "regime_filter": {"block_regimes": ["typo_regime"]},
                },
                "mean-reversion",
            )
        with self.assertRaises(TypeError):
            parse_strategy_spec(
                {
                    "schema_version": 2,
                    "regime_filter": {"block_regimes": "extreme_panic"},
                },
                "mean-reversion",
            )


class _GateClient:
    def __init__(
        self,
        *,
        slots=None,
        workspaces=None,
        replay_tests=None,
        cycles=None,
        record_fail=False,
        cycles_fail=False,
        research_fail=False,
        research_rows=None,
    ) -> None:
        self._slots = slots if slots is not None else []
        self._workspaces = workspaces if workspaces is not None else []
        self._replay_tests = replay_tests if replay_tests is not None else []
        self._cycles = cycles if cycles is not None else []
        self._record_fail = record_fail
        self._cycles_fail = cycles_fail
        self._research_fail = research_fail
        self._research_rows = research_rows if research_rows is not None else _rows(300)
        self.research_calls: list[tuple[str, str, int]] = []
        self.recorded_cycles: list[dict] = []
        self.created_workspaces: list[dict] = []

    def slots(self):
        return self._slots

    def workspaces(self):
        return self._workspaces

    def replay_tests_all(self):
        return self._replay_tests

    def rsi_cycles(self):
        if self._cycles_fail:
            raise OSError("cycles down")
        return self._cycles

    def research_bars(self, symbol, timeframe, limit):
        self.research_calls.append((symbol, timeframe, limit))
        if self._research_fail:
            raise OSError(
                "HTTP Error 409: Conflict: api: replay cursor missing; "
                "run replay backfill first"
            )
        return self._research_rows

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

    def record_rsi_cycle(self, row):
        if self._record_fail:
            raise OSError("cycle persistence down")
        self.recorded_cycles.append(row)
        return {"id": len(self.recorded_cycles)}

    def create_workspace(self, name, config, created_by="rsi-agent"):
        self.created_workspaces.append(
            {"name": name, "config": config, "created_by": created_by}
        )
        return {"id": 99}

    def enqueue_notification(self, *_args, **_kwargs):
        return {}

    def research_cards(self, **_kwargs):
        return []

    def knowledge_cards(self, **_kwargs):
        return []

    def upsert_knowledge_card(self, payload):
        return payload

    def state(self):
        return {"live_workspace_id": 1}

    def trades(self, _limit=200, scope=""):
        self.trade_scopes = getattr(self, "trade_scopes", [])
        self.trade_scopes.append(scope)
        return []


def _slot(
    workspace_id=1,
    instrument="BTCUSD",
    symbol="BTCUSDm",
    timeframe="M15",
    strategy_family="mean-reversion",
):
    workspace = {
        "id": workspace_id,
        "instrument": instrument,
        "symbol": symbol,
        "timeframe": timeframe,
        "session_start_utc": "00:00",
        "session_end_utc": "23:59",
        "target_wr": 40.0,
        "target_rr": 1.5,
        "daily_dd_pct": 3.0,
        "strategy_family": strategy_family,
        "params": {},
    }
    return {
        "id": workspace_id,
        "status": "paper",
        "workspace": workspace,
        "trades": [],
    }


def _payload(**overrides) -> dict:
    payload = {
        "family": "mean-reversion",
        "params": {},
        "hypothesis": "range fade edge",
        "invalidation": "OOS expectancy < 0",
        "evidence_anchors": ["kc_test"],
        "risk_audit_verdict": "PASS",
        "workspace_id": 1,
    }
    payload.update(overrides)
    return payload


def _wf_result(**overrides) -> WFOResult:
    values = {
        "total_oos_n": 20,
        "oos_expectancy_r": 0.25,
        "oos_profit_factor": 1.5,
        "oos_max_dd_r": 1.0,
        "positive_folds": 3,
        "positive_fold_ratio": 0.75,
    }
    values.update(overrides)
    return WFOResult(**values)


class ProposeGateAuditTests(unittest.TestCase):
    def test_propose_rejects_cross_instrument_and_normalizes_timeframe(self) -> None:
        client = _GateClient(slots=[_slot()])
        result = propose_draft_via_gate(client, _payload(symbol="XAUUSDm"))
        self.assertFalse(result["promoted"])
        self.assertTrue(any("does not match" in r for r in result["reasons"]))

        result = propose_draft_via_gate(client, _payload(instrument="XAUUSD"))
        self.assertFalse(result["promoted"])
        self.assertTrue(any("does not match" in r for r in result["reasons"]))

        with (
            mock.patch.object(
                rsi_orchestrator, "walk_forward", return_value=_wf_result()
            ),
            mock.patch.object(
                rsi_orchestrator, "evaluate_wfo_gate", return_value=(False, ["blocked"])
            ),
        ):
            result = propose_draft_via_gate(client, _payload(timeframe="m15"))
        self.assertFalse(result["promoted"])
        self.assertEqual(client.research_calls[-1], ("BTCUSDm", "M15", 30000))

    def test_propose_returns_structured_errors_for_invalid_inputs_and_data(
        self,
    ) -> None:
        client = _GateClient(slots=[_slot()])
        bad_spec = propose_draft_via_gate(
            client, _payload(params={"exit": {"stop_atr": 0.0}})
        )
        self.assertFalse(bad_spec["promoted"])
        self.assertTrue(any("strategy_spec_invalid" in r for r in bad_spec["reasons"]))

        bad_target = propose_draft_via_gate(client, _payload(target_wr=10.0))
        self.assertFalse(bad_target["promoted"])
        self.assertTrue(
            any("invalid_target_config" in r for r in bad_target["reasons"])
        )

        bad_anchors = propose_draft_via_gate(client, _payload(evidence_anchors="kc_x"))
        self.assertFalse(bad_anchors["promoted"])
        self.assertTrue(any("evidence_anchors" in r for r in bad_anchors["reasons"]))

        cycles_client = _GateClient(slots=[_slot()], cycles_fail=True)
        cycles_result = propose_draft_via_gate(cycles_client, _payload())
        self.assertFalse(cycles_result["promoted"])
        self.assertTrue(
            any("rsi_cycles_unavailable" in r for r in cycles_result["reasons"])
        )

        research_client = _GateClient(slots=[_slot()], research_fail=True)
        research_result = propose_draft_via_gate(research_client, _payload())
        self.assertFalse(research_result["promoted"])
        self.assertTrue(
            any("research_bars_unavailable" in r for r in research_result["reasons"])
        )
        self.assertTrue(
            any("replay cursor missing" in r for r in research_result["reasons"])
        )

        with self.assertRaises(ValueError):
            propose_draft_via_gate(client, _payload(limit=100))

    def test_propose_surfaces_cycle_persistence_failure_on_rejection(self) -> None:
        client = _GateClient(slots=[_slot()], record_fail=True)
        with (
            mock.patch.object(
                rsi_orchestrator, "walk_forward", return_value=_wf_result()
            ),
            mock.patch.object(
                rsi_orchestrator, "evaluate_wfo_gate", return_value=(False, ["blocked"])
            ),
        ):
            result = propose_draft_via_gate(client, _payload())
        self.assertFalse(result["promoted"])
        self.assertEqual(result["reasons"], ["blocked"])
        self.assertIn("cycle persistence down", result["cycle_error"])

    def test_historical_failed_replay_without_slot_preserves_config_and_records_cycle(
        self,
    ) -> None:
        failed_workspace = {
            "id": 42,
            "instrument": "XAUUSD",
            "symbol": "XAUUSDm",
            "timeframe": "M15",
            "session_start_utc": "02:00",
            "session_end_utc": "21:00",
            "target_wr": 40.0,
            "target_rr": 1.5,
            "daily_dd_pct": 4.0,
            "strategy_family": "dv-zscore-regime",
            "params": {"z_base": 1.3, "exit": {"stop_atr": 2.0}},
        }
        failed_test = {
            "id": 9,
            "status": "failed",
            "finished_at": "2026-12-20T00:00:00Z",
            "reasons": ["insufficient_sample"],
            "metrics": {"n": 12},
            "target": 200,
            "workspace": failed_workspace,
        }
        client = _GateClient(
            workspaces=[], replay_tests=[failed_test], slots=[], cycles=[]
        )
        packet = _historical_rsi_packet(client)
        self.assertTrue(packet["pending"])
        self.assertEqual(packet["workspace_id"], 42)
        self.assertEqual(packet["workspace"]["params"], failed_workspace["params"])
        self.assertEqual(packet["workspace"]["session_start_utc"], "02:00")
        self.assertEqual(packet["workspace"]["target_rr"], 1.5)

        with (
            mock.patch.object(
                rsi_orchestrator, "walk_forward", return_value=_wf_result()
            ),
            mock.patch.object(
                rsi_orchestrator, "evaluate_wfo_gate", return_value=(False, ["blocked"])
            ),
        ):
            result = propose_draft_via_gate(
                client,
                {
                    "workspace_id": 42,
                    "family": "dv-zscore-regime",
                    "params": {"z_base": 1.4},
                    "hypothesis": "VSI guard",
                    "invalidation": "OOS E < 0",
                    "evidence_anchors": ["kc_test"],
                    "risk_audit_verdict": "PASS",
                },
            )
        self.assertFalse(result["promoted"])
        self.assertEqual(client.research_calls[-1][0:2], ("XAUUSDm", "M15"))
        self.assertEqual(client.recorded_cycles[-1]["live_workspace_id"], 42)
        self.assertEqual(client.recorded_cycles[-1]["instrument"], "XAUUSD")

    def test_propose_rejects_zero_trade_degenerate_candidate(self) -> None:
        client = _GateClient(slots=[_slot()])
        zero = _wf_result(
            total_oos_n=0,
            oos_expectancy_r=0.0,
            oos_profit_factor=0.0,
            positive_folds=0,
            positive_fold_ratio=0.0,
        )
        with (
            mock.patch.object(rsi_orchestrator, "walk_forward", return_value=zero),
            mock.patch.object(
                rsi_orchestrator,
                "evaluate_wfo_gate",
                wraps=rsi_orchestrator.evaluate_wfo_gate,
            ),
        ):
            result = propose_draft_via_gate(client, _payload())
        self.assertFalse(result["promoted"])
        self.assertTrue(any("oos_n 0 < 10" in r for r in result["reasons"]))

    def test_evaluate_rsi_trigger_propagates_cycle_fetch_failure(self) -> None:
        class _Client:
            def state(self):
                return {"live_workspace_id": 1}

            def workspace(self):
                return {
                    "id": 1,
                    "instrument": "BTCUSD",
                    "symbol": "BTCUSDm",
                    "timeframe": "M15",
                    "strategy_family": "donchian-breakout",
                    "target_wr": 45.0,
                    "target_rr": 1.8,
                }

            def trades(self, limit=500, scope=""):
                return [{"r_multiple": -1.0} for _ in range(40)]

            def rsi_cycles(self):
                raise OSError("cycles down")

        with self.assertRaises(OSError):
            evaluate_rsi_trigger(_Client(), min_sample=15)

    def test_market_snapshot_normalizes_timeframe_and_surfaces_tick_failure(
        self,
    ) -> None:
        class _Client:
            def __init__(self):
                self.requested = []

            def research_bars(self, symbol, timeframe, limit):
                self.requested.append((symbol, timeframe, limit))
                return _rows(240)

            def price(self, _symbol):
                raise OSError("quote offline")

            def symbol(self, _name):
                return _symbol()

        client = _Client()
        snapshot = build_market_snapshot(client, " BTCUSDm ", "m15", 200)
        self.assertEqual(client.requested[0][0:2], ("BTCUSDm", "M15"))
        self.assertIsNone(snapshot["spread"])
        self.assertIsNone(snapshot["spread_to_atr"])
        self.assertIn("quote offline", snapshot["tick_error"])
        with self.assertRaises(ValueError):
            build_market_snapshot(client, "BTCUSDm", "M7", 200)


class OptimizerCursorAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        optimizer._LAST_SKIP.clear()

    def tearDown(self) -> None:
        optimizer._LAST_SKIP.clear()

    def _core(self, cursors, rows=None, research_fail=None, cursor_fail=False):
        class _Core:
            def __init__(self):
                self.research_calls = []
                self.requests = []

            def canonical_symbols(self):
                return [
                    {
                        "canonical": "XAUUSD",
                        "broker_symbol": "XAUUSDm",
                        "resolved": True,
                    }
                ]

            def workspaces(self):
                return [
                    {
                        "id": 1,
                        "status": "paper",
                        "instrument": "XAUUSD",
                        "strategy_family": "dv-zscore-regime",
                    }
                ]

            def settings(self):
                return {"gate_target_trades": 200}

            def replay_tests(self):
                return []

            def gate(self, _workspace_id):
                return {"pass": False}

            def replay_cursors(self):
                if cursor_fail:
                    raise OSError("core down")
                return cursors

            def research_bars(self, symbol, timeframe, limit):
                self.research_calls.append((symbol, timeframe, limit))
                if research_fail is not None:
                    raise research_fail
                return rows or []

            def _request(self, method, path, body=None, **_kwargs):
                self.requests.append((method, path, body))
                return {"id": 10}

        return _Core()

    def test_missing_cursor_skips_without_research_and_dedupes_logs(self) -> None:
        core = self._core([])
        out = io.StringIO()
        with mock.patch.object(optimizer, "core_client", core), redirect_stdout(out):
            optimizer.poll_once()
            optimizer.poll_once()
        self.assertEqual(core.research_calls, [])
        self.assertEqual(out.getvalue().count("replay cursor missing"), 1)

    def test_m15_cursor_is_selected_over_late_listed_other_timeframes(self) -> None:
        cursors = [
            {
                "symbol": "XAUUSDm",
                "timeframe": "M15",
                "replay_cursor_ts": "2026-06-25T00:00:00+00:00",
                "realtime_cursor_ts": "2026-12-21T00:00:00+00:00",
            },
            {
                "symbol": "XAUUSDm",
                "timeframe": "M5",
                "replay_cursor_ts": "2026-12-20T00:00:00+00:00",
                "realtime_cursor_ts": "2026-12-21T00:00:00+00:00",
            },
        ]
        core = self._core(cursors)
        with (
            mock.patch.object(optimizer, "core_client", core),
            redirect_stdout(io.StringIO()),
        ):
            optimizer.poll_once()
        self.assertEqual(core.research_calls[0][0:2], ("XAUUSD", "M15"))

    def test_http_409_cursor_missing_is_handled_without_log_spam(self) -> None:
        cursor = [
            {
                "symbol": "XAUUSDm",
                "timeframe": "M15",
                "replay_cursor_ts": "2026-06-25T00:00:00+00:00",
                "realtime_cursor_ts": "2026-12-21T00:00:00+00:00",
            }
        ]
        error = urllib.error.HTTPError(
            "http://core/api/research/bars",
            409,
            "Conflict",
            {},
            io.BytesIO(b'{"error":"api: replay cursor missing"}'),
        )
        core = self._core(cursor)
        core.research_bars = mock.Mock(side_effect=error)
        out = io.StringIO()
        with mock.patch.object(optimizer, "core_client", core), redirect_stdout(out):
            optimizer.poll_once()
            optimizer.poll_once()
        self.assertEqual(out.getvalue().count("replay cursor missing"), 1)

    def test_stale_research_bars_are_skipped_before_candidate_creation(self) -> None:
        cursor = [
            {
                "symbol": "XAUUSDm",
                "timeframe": "M15",
                "replay_cursor_ts": "2026-06-25T00:00:00+00:00",
                "realtime_cursor_ts": "2026-12-21T00:00:00+00:00",
            }
        ]
        rows = _rows(600)
        last_ts = 1760000000
        for index, row in enumerate(rows):
            row["ts"] = last_ts - (len(rows) - 1 - index) * 900
        core = self._core(cursor, rows=rows)
        out = io.StringIO()
        with mock.patch.object(optimizer, "core_client", core), redirect_stdout(out):
            optimizer.poll_once()
        self.assertEqual(core.requests, [])
        self.assertIn("stale", out.getvalue())

    def test_cursor_endpoint_failure_fails_closed_without_research(self) -> None:
        core = self._core([], cursor_fail=True)
        out = io.StringIO()
        with mock.patch.object(optimizer, "core_client", core), redirect_stdout(out):
            self.assertEqual(optimizer.poll_once(), 0)
        self.assertEqual(core.research_calls, [])
        self.assertIn("replay cursors unavailable", out.getvalue())


class AppWfoParityAuditTests(unittest.TestCase):
    def _client(self, *, cycles=None, rows=None, research_fail=None):
        class _Core:
            def __init__(self):
                self.research_calls = []
                self.cycles = cycles or []
                self.rows = rows if rows is not None else _rows(300)
                self.fail = research_fail

            def slots(self):
                return [
                    _slot(
                        workspace_id=7,
                        strategy_family="donchian-breakout",
                    )
                ]

            def workspaces(self):
                return []

            def rsi_cycles(self):
                return self.cycles

            def research_bars(self, symbol, timeframe, limit):
                self.research_calls.append((symbol, timeframe, limit))
                if self.fail is not None:
                    raise self.fail
                return self.rows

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

        return _Core()

    def test_app_wfo_uses_live_parity_same_default_limit_and_workspace_session(
        self,
    ) -> None:
        client = self._client()
        calls = []

        def fake_walk_forward(bars, factory, costs, **kwargs):
            calls.append(kwargs)
            if kwargs["family"] == "mean-reversion":
                return _wf_result(oos_expectancy_r=0.25)
            return _wf_result(oos_expectancy_r=0.30)

        with (
            mock.patch.object(app, "core_client", client),
            mock.patch.object(app, "walk_forward", side_effect=fake_walk_forward),
        ):
            result = app.backtest_wfo(
                {
                    "symbol": "BTCUSDm",
                    "timeframe": "m15",
                    "family": "mean-reversion",
                    "params": {},
                    "workspace_id": 7,
                }
            )
        self.assertEqual(result["timeframe"], "M15")
        self.assertEqual(client.research_calls[0], ("BTCUSDm", "M15", 30000))
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["session_start_utc"], "00:00")
        self.assertEqual(calls[0]["family"], "mean-reversion")
        self.assertEqual(calls[1]["family"], "donchian-breakout")
        self.assertTrue(result["live_parity_checked"])
        self.assertIsNotNone(result["live_wfo"])
        self.assertFalse(result["gate_passed"])
        self.assertTrue(any("hurdle 0.3500" in r for r in result["gate_reasons"]))

    def test_app_wfo_rejects_understated_n_trials_from_cycle_history(self) -> None:
        client = self._client(
            cycles=[
                {"instrument": "BTCUSD", "timeframe": "M15"},
                {"instrument": "BTCUSD", "timeframe": "M15"},
            ]
        )
        with (
            mock.patch.object(app, "core_client", client),
            mock.patch.object(app, "walk_forward") as walk_forward_mock,
        ):
            rejected = app.backtest_wfo(
                {
                    "symbol": "BTCUSDm",
                    "family": "mean-reversion",
                    "params": {},
                    "workspace_id": 7,
                    "n_trials": 1,
                }
            )
        self.assertFalse(rejected["gate_passed"])
        self.assertTrue(
            any("n_trials 1 < required 3" in r for r in rejected["gate_reasons"])
        )
        self.assertEqual(walk_forward_mock.call_count, 0)

    def test_app_wfo_returns_structured_failures(self) -> None:
        client = self._client()
        with mock.patch.object(app, "core_client", client):
            bad_tf = app.backtest_wfo(
                {
                    "symbol": "BTCUSDm",
                    "timeframe": "M7",
                    "family": "mean-reversion",
                }
            )
        self.assertFalse(bad_tf["gate_passed"])
        self.assertTrue(
            any("unsupported_timeframe" in r for r in bad_tf["gate_reasons"])
        )

        failing = self._client()
        failing.fail = OSError(
            "HTTP Error 409: Conflict: api: replay cursor missing; "
            "run replay backfill first"
        )
        with mock.patch.object(app, "core_client", failing):
            result = app.backtest_wfo(
                {
                    "symbol": "BTCUSDm",
                    "family": "mean-reversion",
                    "params": {},
                }
            )
        self.assertFalse(result["gate_passed"])
        self.assertTrue(
            any("research_bars_unavailable" in r for r in result["gate_reasons"])
        )

        short = self._client(rows=_rows(100))
        with mock.patch.object(app, "core_client", short):
            result = app.backtest_wfo(
                {
                    "symbol": "BTCUSDm",
                    "family": "mean-reversion",
                    "params": {},
                    "limit": 160,
                }
            )
        self.assertFalse(result["gate_passed"])
        self.assertTrue(any("insufficient_bars" in r for r in result["gate_reasons"]))


if __name__ == "__main__":
    unittest.main()
