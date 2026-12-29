"""Unit tests for the upgraded Hermes autonomous quant tools plugin."""

from __future__ import annotations

import importlib.util
import io
import json
import pathlib
import re
import unittest
import urllib.error
from unittest import mock

PLUGIN_DIR = pathlib.Path(__file__).parent
SPEC = importlib.util.spec_from_file_location(
    "tools_plugin", PLUGIN_DIR / "__init__.py"
)
tools = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tools)


class FakeCaller:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict | None]] = []

    def __call__(
        self, method: str, path: str, body: dict | None = None, **_kwargs
    ) -> dict:
        self.calls.append((method, path, body))
        return {"ok": True}


class ToolPluginTests(unittest.TestCase):
    def setUp(self) -> None:
        self.core_fake = FakeCaller()
        self.brain_fake = FakeCaller()
        self.orig_core = tools._core
        self.orig_brain = tools._brain
        tools._core = self.core_fake
        tools._brain = self.brain_fake

    def tearDown(self) -> None:
        tools._core = self.orig_core
        tools._brain = self.orig_brain

    def test_manifest_and_registered_tools_stay_100pct_synced(self) -> None:
        yaml_text = (PLUGIN_DIR / "plugin.yaml").read_text()
        manifest_tools = re.findall(
            r"^\s*-\s+([a-z0-9_]+)\s*$", yaml_text, re.MULTILINE
        )
        registered: list[str] = []

        class FakeCtx:
            def register_tool(self, *, name, toolset, schema, handler) -> None:
                registered.append(name)
                self.assertEqual_schema = schema["name"] == name

        tools.register(FakeCtx())
        self.assertEqual(manifest_tools, registered)
        self.assertEqual(len(registered), 17)

    def test_authority_ceiling_forbids_discretionary_orders_and_resume(self) -> None:
        names = {name for name, _, _ in tools.TOOL_SPECS}
        for forbidden in (
            "mt5_place_order",
            "mt5_close",
            "mt5_resume",
            "mt5_activate",
            "mt5_set_live",
        ):
            self.assertNotIn(forbidden, names)

    def test_core_read_and_halt_tools(self) -> None:
        tools.quant_state({})
        tools.quant_workspace_live(None)
        tools.quant_workspaces(None)
        tools.quant_gate(None)
        tools.quant_trades({"limit": 25, "scope": "live"})
        tools.quant_postmortems({"limit": 20})
        tools.mt5_positions(None)
        tools.mt5_halt({"reason": "runaway spread"})

        paths = [(m, p) for m, p, _ in self.core_fake.calls]
        self.assertEqual(
            paths,
            [
                ("GET", "/api/state"),
                ("GET", "/api/workspace"),
                ("GET", "/api/workspaces"),
                ("GET", "/api/gate"),
                ("GET", "/api/trades?limit=25&scope=live"),
                ("GET", "/api/postmortems?limit=20"),
                ("GET", "/api/positions"),
                ("POST", "/api/halt"),
            ],
        )
        self.assertEqual(self.core_fake.calls[-1][2]["source"], "hermes-agent")

    def test_brain_snapshot_macro_rag_wfo_and_draft_tools(self) -> None:
        tools.quant_market_snapshot(
            {"symbol": "BTCUSDm", "timeframe": "M15", "limit": 160}
        )
        tools.quant_macro_bias({"instrument": "btcusd"})
        tools.quant_rag_search(
            {
                "query": "FOMC BTCUSD",
                "tickers": ["BTCUSD"],
                "published_after": "2026-12-01T00:00:00Z",
            }
        )
        tools.quant_rag_get({"card_id": "kc_fomc_1"})
        tools.quant_rag_ingest(
            {
                "card_type": "macro_event",
                "title": "t",
                "summary": "s",
                "source_grade": "A",
                "verdict": "supported",
            }
        )
        tools.quant_rag_retract({"card_id": "kc_fomc_1", "reason": "falsified"})
        tools.quant_backtest_wfo(
            {
                "symbol": "BTCUSDm",
                "timeframe": "M15",
                "family": "dv-zscore-regime",
                "folds": 4,
            }
        )
        tools.quant_rsi_pending({"min_sample": 30})
        out = json.loads(
            tools.quant_propose_draft(
                {
                    "family": "dv-zscore-regime",
                    "params": {"schema_version": 2},
                    "hypothesis": "VSI guard cuts drawdown",
                    "invalidation": "OOS E < 0",
                    "evidence_anchors": ["kc_fomc_1"],
                    "risk_audit_verdict": "PASS",
                }
            )
        )
        self.assertTrue(out["ok"])
        paths = [(m, p) for m, p, _ in self.brain_fake.calls]
        self.assertEqual(
            paths,
            [
                ("GET", "/market/snapshot?symbol=BTCUSDm&timeframe=M15&limit=160"),
                ("GET", "/macro/bias?instrument=BTCUSD"),
                ("POST", "/rag/search"),
                ("GET", "/rag/card?id=kc_fomc_1"),
                ("POST", "/rag/ingest"),
                ("POST", "/rag/retract"),
                ("POST", "/backtest/wfo"),
                ("GET", "/rsi/pending?min_sample=30"),
                ("POST", "/rsi/propose-draft"),
            ],
        )


class ToolPluginAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self.core_fake = FakeCaller()
        self.brain_fake = FakeCaller()
        self.orig_core = tools._core
        self.orig_brain = tools._brain
        tools._core = self.core_fake
        tools._brain = self.brain_fake

    def tearDown(self) -> None:
        tools._core = self.orig_core
        tools._brain = self.orig_brain

    def test_http_error_body_is_parsed_not_double_encoded(self) -> None:
        error = urllib.error.HTTPError(
            "http://brain/rsi/propose-draft",
            400,
            "Bad Request",
            {},
            io.BytesIO(b'{"error":"rsi: unknown strategy family"}'),
        )
        with mock.patch.object(tools.urllib.request, "urlopen", side_effect=error):
            out = tools._http_json("http://brain", "POST", "/rsi/propose-draft", {})
        self.assertEqual(out["error"], "rsi: unknown strategy family")
        self.assertEqual(out["status"], 400)

    def test_schema_contract_matches_brain_limits_and_fields(self) -> None:
        specs = {name: schema for name, _, schema in tools.TOOL_SPECS}
        wfo = specs["quant_backtest_wfo"]["parameters"]["properties"]
        self.assertIn("workspace_id", wfo)
        self.assertIn("instrument", wfo)
        self.assertIn("session_start_utc", wfo)
        self.assertEqual(wfo["folds"]["minimum"], 4)
        self.assertEqual(wfo["folds"]["maximum"], 20)
        self.assertEqual(wfo["n_trials"]["maximum"], 100000)
        self.assertEqual(wfo["limit"]["minimum"], 160)
        self.assertEqual(wfo["limit"]["maximum"], 60000)
        pending = specs["quant_rsi_pending"]["parameters"]["properties"]
        self.assertEqual(pending["min_sample"]["minimum"], 15)
        proposal = specs["quant_propose_draft"]["parameters"]["properties"]
        self.assertIn("instrument", proposal)
        self.assertEqual(proposal["evidence_anchors"]["minItems"], 1)

    def test_tool_handlers_normalize_and_forward_new_params(self) -> None:
        tools.quant_backtest_wfo(
            {
                "symbol": " BTCUSDm ",
                "timeframe": "m15",
                "family": "Mean-Reversion",
                "params": {},
                "workspace_id": 7,
                "instrument": "btcusd",
                "session_start_utc": "01:00",
                "session_end_utc": "22:00",
            }
        )
        body = self.brain_fake.calls[-1][2]
        self.assertEqual(body["symbol"], "BTCUSDm")
        self.assertEqual(body["timeframe"], "M15")
        self.assertEqual(body["family"], "mean-reversion")
        self.assertEqual(body["workspace_id"], 7)
        self.assertEqual(body["instrument"], "BTCUSD")
        self.assertEqual(body["session_start_utc"], "01:00")
        self.assertEqual(body["session_end_utc"], "22:00")
        self.assertEqual(body["limit"], 30000)
        self.assertEqual(body["folds"], 4)

        tools.quant_market_snapshot(
            {"symbol": " BTCUSDm ", "timeframe": "m15", "limit": 160}
        )
        self.assertEqual(
            self.brain_fake.calls[-1][1],
            "/market/snapshot?symbol=BTCUSDm&timeframe=M15&limit=160",
        )

        tools.quant_propose_draft(
            {
                "family": "Mean-Reversion",
                "timeframe": "h1",
                "symbol": " BTCUSDm ",
                "instrument": "btcusd",
                "params": {},
            }
        )
        proposal_body = self.brain_fake.calls[-1][2]
        self.assertEqual(proposal_body["family"], "mean-reversion")
        self.assertEqual(proposal_body["timeframe"], "H1")
        self.assertEqual(proposal_body["symbol"], "BTCUSDm")
        self.assertEqual(proposal_body["instrument"], "BTCUSD")


if __name__ == "__main__":
    unittest.main()
