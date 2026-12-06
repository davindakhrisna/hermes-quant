"""Unit tests for the upgraded Hermes autonomous quant tools plugin."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import re
import unittest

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


if __name__ == "__main__":
    unittest.main()
