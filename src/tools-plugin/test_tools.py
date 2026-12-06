"""Tests for the tool handlers: parameter parsing and request shaping.

They run without a control plane by replacing the module's HTTP helper.
"""
import importlib.util
import json
import pathlib
import unittest

SPEC = importlib.util.spec_from_file_location(
    "tools_plugin", pathlib.Path(__file__).with_name("__init__.py"))
tools = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tools)


class FakeRequest:
    def __init__(self):
        self.calls = []

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        if path == "/api/state":
            return {"live_workspace_id": 1, "halted": False}
        return {"ok": True, "bars": [{"ts": 1}], "positions": []}


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeRequest()
        self.original = tools._request
        tools._request = self.fake

    def tearDown(self):
        tools._request = self.original

    def test_bars_uses_params(self):
        tools.mt5_bars({"symbol": "BTCUSDm", "timeframe": "H1", "limit": 5})
        self.assertEqual(self.fake.calls[0][1], "/api/bars?symbol=BTCUSDm&timeframe=H1&limit=5")

    def test_order_forwards_stop_and_risk(self):
        tools.mt5_place_order({"symbol": "BTCUSDm", "side": "buy", "volume": 99, "sl": 42000, "risk_pct": 0.25})
        body = self.fake.calls[-1][2]
        self.assertEqual(body["sl"], 42000)
        self.assertEqual(body["risk_pct"], 0.25)
        self.assertEqual(body["side"], "buy")

    def test_close_builds_ticket_path(self):
        tools.mt5_close({"ticket": "12345"})
        self.assertEqual(self.fake.calls[-1], ("POST", "/api/positions/12345/close", {}))

    def test_halt_default_reason(self):
        tools.mt5_halt({})
        self.assertEqual(self.fake.calls[-1][2]["reason"], "agent halt")

    def test_backtest_shapes_payload(self):
        captured = {}

        def fake(payload):
            captured.update(payload)
            return {"metrics": {"n": 1}}

        original = tools._brain_request
        tools._brain_request = fake
        try:
            tools.quant_backtest({"symbol": "BTCUSDm", "timeframe": "M5",
                                  "family": "mean-reversion", "params": {"period": 20}})
        finally:
            tools._brain_request = original
        self.assertEqual(captured["symbol"], "BTCUSDm")
        self.assertEqual(captured["family"], "mean-reversion")
        self.assertEqual(captured["params"]["period"], 20)
        self.assertEqual(captured["limit"], 1000)

    def test_zero_arg_tools_accept_empty_params(self):
        tools.mt5_state({})
        tools.mt5_gate(None)
        tools.mt5_positions(None)
        self.assertEqual(len(self.fake.calls), 3)


if __name__ == "__main__":
    unittest.main()