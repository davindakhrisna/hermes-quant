"""Unit tests for the MT5 HTTP bridge payload helpers."""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from types import SimpleNamespace


def _load_bridge():
    if "mt5linux" not in sys.modules:
        stub = types.ModuleType("mt5linux")
        stub.MetaTrader5 = object
        sys.modules["mt5linux"] = stub
    return importlib.import_module("bridge")


bridge = _load_bridge()


class FakeClient:
    def __init__(self, filling_mode: int = 2) -> None:
        self.selected: list[tuple[str, bool]] = []
        self.copy_args: list[tuple[str, int, int, int]] = []
        self.orders_sent: list[dict] = []
        self.filling_mode = filling_mode
        self.positions = [
            SimpleNamespace(
                ticket=42,
                symbol="BTCUSDm",
                type=0,
                volume=0.05,
                price_open=90000.0,
                price_current=90500.0,
                sl=89000.0,
                tp=92000.0,
                profit=25.0,
                magic=7,
                comment="hermes-quant",
            )
        ]

    def symbol_select(self, name: str, enable: bool) -> bool:
        self.selected.append((name, enable))
        return name != "MISSING"

    def copy_rates_from_pos(self, symbol: str, tf: int, start_pos: int, count: int):
        self.copy_args.append((symbol, tf, start_pos, count))
        return [
            {
                "time": 1700000000,
                "open": 90000.0,
                "high": 90100.0,
                "low": 89900.0,
                "close": 90050.0,
                "tick_volume": 123,
            }
        ]

    def symbol_info_tick(self, name: str):
        return SimpleNamespace(bid=90000.0, ask=90010.0, time=1700000060)

    def symbol_info(self, name: str):
        return SimpleNamespace(
            name=name,
            description="Bitcoin vs USD",
            trade_contract_size=1.0,
            trade_tick_size=0.01,
            trade_tick_value=0.01,
            volume_min=0.01,
            volume_max=100.0,
            volume_step=0.01,
            digits=2,
            filling_mode=self.filling_mode,
            swap_long=-12.5,
            swap_short=-5.0,
        )

    def positions_get(self):
        return self.positions

    def order_send(self, request: dict):
        self.orders_sent.append(request)
        return SimpleNamespace(
            retcode=10009, order=99, price=request.get("price", 0.0), comment="done"
        )

    def last_error(self):
        return (0, "ok")


class BridgeTests(unittest.TestCase):
    def test_bars_defaults_to_closed_candles_and_supports_m30_d1(self) -> None:
        client = FakeClient()
        rows = bridge.bars_payload(client, "BTCUSDm", "D1", 100)
        self.assertEqual(len(rows), 1)
        self.assertEqual(client.copy_args[-1], ("BTCUSDm", 16408, 1, 100))

        bridge.bars_payload(client, "BTCUSDm", "M30", 50, include_forming=True)
        self.assertEqual(client.copy_args[-1], ("BTCUSDm", 30, 0, 50))

    def test_order_selects_symbol_and_sets_price_deviation_and_filling(self) -> None:
        client = FakeClient(filling_mode=2)  # IOC
        res = bridge.order_payload(
            client,
            {
                "symbol": "BTCUSDm",
                "side": "buy",
                "volume": 0.01,
                "sl": 89000.0,
                "tp": 92000.0,
            },
        )
        self.assertEqual(res["retcode"], 10009)
        self.assertIn(("BTCUSDm", True), client.selected)
        sent = client.orders_sent[-1]
        self.assertEqual(sent["price"], 90010.0)
        self.assertEqual(sent["type_filling"], bridge.ORDER_FILLING_IOC)
        self.assertEqual(sent["deviation"], 20)

    def test_filling_mode_fok_and_return_fallback(self) -> None:
        self.assertEqual(
            bridge.resolve_filling_mode(FakeClient(filling_mode=1), "USTECm"),
            bridge.ORDER_FILLING_FOK,
        )
        self.assertEqual(
            bridge.resolve_filling_mode(FakeClient(filling_mode=0), "XAUUSDm"),
            bridge.ORDER_FILLING_RETURN,
        )

    def test_close_and_modify_position(self) -> None:
        client = FakeClient(filling_mode=1)
        mod = bridge.modify_payload(client, {"ticket": 42, "sl": 90000.0})
        self.assertEqual(mod["retcode"], 10009)
        self.assertEqual(client.orders_sent[-1]["action"], bridge.TRADE_ACTION_SLTP)
        self.assertEqual(client.orders_sent[-1]["sl"], 90000.0)
        self.assertEqual(client.orders_sent[-1]["tp"], 92000.0)

        closed = bridge.close_payload(client, {"ticket": 42})
        self.assertEqual(closed["retcode"], 10009)
        self.assertEqual(client.orders_sent[-1]["price"], 90000.0)
        self.assertEqual(
            client.orders_sent[-1]["type_filling"], bridge.ORDER_FILLING_FOK
        )

    def test_positions_include_sl_and_tp(self) -> None:
        rows = bridge.positions_payload(FakeClient())
        self.assertEqual(rows[0]["sl"], 89000.0)
        self.assertEqual(rows[0]["tp"], 92000.0)


if __name__ == "__main__":
    unittest.main()
