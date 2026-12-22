"""Unit tests for the MT5 HTTP bridge payload helpers."""

from __future__ import annotations

import importlib
import sys
import types
import unittest
import unittest.mock
from datetime import UTC, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo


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

    @unittest.mock.patch.object(bridge, "BROKER_TZ_OFFSET_SECONDS", 7200)
    @unittest.mock.patch.object(
        bridge, "_BROKER_DST_ZONE", ZoneInfo("America/New_York")
    )
    def test_broker_time_converts_standard_and_dst_wall_clock(self) -> None:
        winter_wall = int(datetime(2026, 12, 22, 10, 15, tzinfo=UTC).timestamp())
        summer_wall = int(datetime(2026, 7, 24, 6, 0, tzinfo=UTC).timestamp())
        self.assertEqual(
            bridge._to_utc_epoch(winter_wall),
            int(datetime(2026, 12, 22, 8, 15, tzinfo=UTC).timestamp()),
        )
        self.assertEqual(
            bridge._to_utc_epoch(summer_wall),
            int(datetime(2026, 7, 24, 3, 0, tzinfo=UTC).timestamp()),
        )

    @unittest.mock.patch.object(bridge, "BROKER_TZ_OFFSET_SECONDS", 7200)
    @unittest.mock.patch.object(
        bridge, "_BROKER_DST_ZONE", ZoneInfo("America/New_York")
    )
    def test_broker_time_dst_boundaries(self) -> None:
        def wall(year: int, month: int, day: int, hour: int, minute: int) -> int:
            return int(datetime(year, month, day, hour, minute, tzinfo=UTC).timestamp())

        def utc(year: int, month: int, day: int, hour: int, minute: int) -> int:
            return int(datetime(year, month, day, hour, minute, tzinfo=UTC).timestamp())

        cases = [
            (wall(2026, 11, 1, 7, 30), utc(2026, 11, 1, 4, 30)),
            (wall(2026, 11, 1, 8, 30), utc(2026, 11, 1, 5, 30)),
            (wall(2026, 11, 1, 9, 30), utc(2026, 11, 1, 7, 30)),
            (wall(2026, 3, 8, 8, 30), utc(2026, 3, 8, 6, 30)),
            (wall(2026, 3, 8, 10, 30), utc(2026, 3, 8, 7, 30)),
        ]
        for raw, want in cases:
            self.assertEqual(bridge._to_utc_epoch(raw), want)

    def test_request_broker_time_and_trading_mode_headers(self) -> None:
        offset, zone = bridge._request_broker_time(
            {
                "X-Broker-TZ-Offset-Seconds": "7200",
                "X-Broker-TZ-DST-Zone": "America/New_York",
            }
        )
        self.assertEqual(offset, 7200)
        self.assertEqual(str(zone), "America/New_York")
        self.assertEqual(
            bridge._request_trading_mode({"X-Trading-Mode": "heretic"}), "HERETIC"
        )
        with self.assertRaises(ValueError):
            bridge._request_broker_time({"X-Broker-TZ-Offset-Seconds": "99"})
        with self.assertRaises(ValueError):
            bridge._request_trading_mode({"X-Trading-Mode": "YOLO"})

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

    def test_positions_none_raises_instead_of_empty_list(self) -> None:
        client = FakeClient()
        client.positions = None
        with self.assertRaises(RuntimeError):
            bridge.positions_payload(client)

    def test_close_rejects_zero_tick_and_non_fill_retcode(self) -> None:
        client = FakeClient()
        client.symbol_info_tick = lambda _name: SimpleNamespace(
            bid=0.0, ask=0.0, time=0
        )
        with self.assertRaises(ValueError):
            bridge.close_payload(client, {"ticket": 42})

        client2 = FakeClient()
        client2.order_send = lambda req: SimpleNamespace(
            retcode=10018, order=0, price=0.0, comment="market closed"
        )
        with self.assertRaises(RuntimeError):
            bridge.close_payload(client2, {"ticket": 42})

    def test_order_and_modify_round_sl_tp_to_symbol_digits(self) -> None:
        client = FakeClient()
        bridge.order_payload(
            client,
            {
                "symbol": "BTCUSDm",
                "side": "buy",
                "volume": 0.01,
                "sl": 89000.129456,
                "tp": 92000.987654,
            },
        )
        sent = client.orders_sent[-1]
        self.assertEqual(sent["sl"], 89000.13)
        self.assertEqual(sent["tp"], 92000.99)

        bridge.modify_payload(
            client, {"ticket": 42, "sl": 90000.12345, "tp": 92500.55678}
        )
        mod_sent = client.orders_sent[-1]
        self.assertEqual(mod_sent["sl"], 90000.12)
        self.assertEqual(mod_sent["tp"], 92500.56)

    def test_connect_closes_socket_when_initialize_fails(self) -> None:
        closed = []

        class FailingMT5:
            def __init__(self, host: str, port: int) -> None:
                self._MetaTrader5__conn = SimpleNamespace(
                    close=lambda: closed.append(True)
                )

            def initialize(self) -> bool:
                return False

            def last_error(self):
                return (-1, "init failed")

        orig = bridge.MetaTrader5
        try:
            bridge.MetaTrader5 = FailingMT5
            with self.assertRaises(RuntimeError):
                bridge.connect()
        finally:
            bridge.MetaTrader5 = orig
        self.assertEqual(closed, [True])


if __name__ == "__main__":
    unittest.main()


class GuiBridgeTests(unittest.TestCase):
    def test_gui_order_uses_manual_dialog_and_waits_for_exact_position(self) -> None:
        client = FakeClient()
        client.positions = []
        calls = []

        def fake_gui(path, payload=None, timeout=None):
            calls.append((path, payload))
            client.positions = [
                SimpleNamespace(
                    ticket=100,
                    symbol="BTCUSDm",
                    type=0,
                    volume=0.01,
                    price_open=90010.0,
                    sl=89000.0,
                    tp=92000.0,
                    magic=0,
                    comment="",
                )
            ]
            return {"ok": True}

        with unittest.mock.patch.object(bridge, "_gui_call", side_effect=fake_gui):
            res = bridge.order_payload_gui(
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
        self.assertEqual(res["ticket"], 100)
        self.assertEqual(res["price"], 90010.0)
        self.assertEqual(client.orders_sent, [])
        self.assertEqual(calls[-1][0], "/order")
        payload = calls[-1][1]
        self.assertEqual(payload["volume"], "0.01")
        self.assertEqual(payload["sl"], "89000.00")
        self.assertEqual(payload["tp"], "92000.00")

    def test_gui_order_fails_loud_when_position_mismatches(self) -> None:
        client = FakeClient()
        client.positions = []

        def fake_gui(path, payload=None, timeout=None):
            client.positions = [
                SimpleNamespace(
                    ticket=101,
                    symbol="BTCUSDm",
                    type=0,
                    volume=0.01,
                    price_open=90010.0,
                    sl=1.0,
                    tp=92000.0,
                    magic=0,
                    comment="",
                )
            ]
            return {"ok": True}

        with (
            unittest.mock.patch.object(bridge, "_gui_call", side_effect=fake_gui),
            unittest.mock.patch.object(bridge, "GUI_CONFIRM_TIMEOUT", 0.05),
            unittest.mock.patch.object(bridge, "GUI_POLL_INTERVAL", 0.005),
            self.assertRaises(RuntimeError),
        ):
            bridge.order_payload_gui(
                client,
                {
                    "symbol": "BTCUSDm",
                    "side": "buy",
                    "volume": 0.01,
                    "sl": 89000.0,
                    "tp": 92000.0,
                },
            )
        self.assertEqual(client.orders_sent, [])

    def test_gui_order_propagates_agent_failure_without_api_fallback(self) -> None:
        client = FakeClient()

        with (
            unittest.mock.patch.object(
                bridge,
                "_gui_call",
                side_effect=RuntimeError("dialog readback failed"),
            ),
            self.assertRaisesRegex(RuntimeError, "readback failed"),
        ):
            bridge.order_payload_gui(
                client,
                {
                    "symbol": "BTCUSDm",
                    "side": "buy",
                    "volume": 0.01,
                    "sl": 89000.0,
                    "tp": 92000.0,
                },
            )
        self.assertEqual(client.orders_sent, [])

    def test_gui_close_waits_for_flat_position_and_reads_closing_deal(self) -> None:
        client = FakeClient()
        calls = []

        def fake_gui(path, payload=None, timeout=None):
            calls.append((path, payload))
            client.positions = []
            return {"ok": True}

        deals = [
            {
                "ticket": 500,
                "position": 42,
                "entry": 1,
                "price": 90005.5,
                "time": 1700000100,
            }
        ]
        with (
            unittest.mock.patch.object(bridge, "_gui_call", side_effect=fake_gui),
            unittest.mock.patch.object(bridge, "deals_payload", return_value=deals),
        ):
            res = bridge.close_payload_gui(client, {"ticket": 42})
        self.assertEqual(res["retcode"], 10009)
        self.assertEqual(res["price"], 90005.5)
        self.assertEqual(calls[-1][0], "/close")
        self.assertEqual(calls[-1][1]["expected_volume"], 0.05)

    def test_gui_modify_rounds_and_confirms_new_stops(self) -> None:
        client = FakeClient()
        calls = []

        def fake_gui(path, payload=None, timeout=None):
            calls.append((path, payload))
            client.positions[0].sl = payload["expected_sl"]
            client.positions[0].tp = payload["expected_tp"]
            return {"ok": True}

        with unittest.mock.patch.object(bridge, "_gui_call", side_effect=fake_gui):
            res = bridge.modify_payload_gui(
                client,
                {"ticket": 42, "sl": 90000.12345, "tp": 92500.55678},
            )
        self.assertEqual(res["retcode"], 10009)
        self.assertEqual(res["sl"], 90000.12)
        self.assertEqual(res["tp"], 92500.56)
        payload = calls[-1][1]
        self.assertEqual(payload["current_sl"], 89000.0)
        self.assertEqual(payload["current_tp"], 92000.0)
        self.assertEqual(payload["sl"], "90000.12")
        self.assertEqual(payload["tp"], "92500.56")


class GuiTimeoutTests(unittest.TestCase):
    def test_gui_order_times_out_when_no_position_appears(self) -> None:
        client = FakeClient()
        client.positions = []
        with (
            unittest.mock.patch.object(bridge, "_gui_call", return_value={"ok": True}),
            unittest.mock.patch.object(bridge, "GUI_CONFIRM_TIMEOUT", 0.03),
            unittest.mock.patch.object(bridge, "GUI_POLL_INTERVAL", 0.005),
            self.assertRaisesRegex(RuntimeError, "gui order not confirmed"),
        ):
            bridge.order_payload_gui(
                client,
                {
                    "symbol": "BTCUSDm",
                    "side": "buy",
                    "volume": 0.01,
                    "sl": 89000.0,
                    "tp": 92000.0,
                },
            )
        self.assertEqual(client.orders_sent, [])

    def test_gui_modify_times_out_when_stops_do_not_change(self) -> None:
        client = FakeClient()
        with (
            unittest.mock.patch.object(bridge, "_gui_call", return_value={"ok": True}),
            unittest.mock.patch.object(bridge, "GUI_CONFIRM_TIMEOUT", 0.03),
            unittest.mock.patch.object(bridge, "GUI_POLL_INTERVAL", 0.005),
            self.assertRaisesRegex(RuntimeError, "gui modify not confirmed"),
        ):
            bridge.modify_payload_gui(client, {"ticket": 42, "sl": 90000.0})
        self.assertEqual(client.orders_sent, [])

    def test_gui_close_times_out_when_position_stays_open(self) -> None:
        client = FakeClient()
        with (
            unittest.mock.patch.object(bridge, "_gui_call", return_value={"ok": True}),
            unittest.mock.patch.object(bridge, "GUI_CONFIRM_TIMEOUT", 0.03),
            unittest.mock.patch.object(bridge, "GUI_POLL_INTERVAL", 0.005),
            self.assertRaisesRegex(RuntimeError, "gui close not confirmed"),
        ):
            bridge.close_payload_gui(client, {"ticket": 42})
        self.assertEqual(client.orders_sent, [])
