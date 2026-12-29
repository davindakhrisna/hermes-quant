"""Unit tests for the MT5 HTTP bridge payload helpers."""

from __future__ import annotations

import importlib
import io
import json
import sys
import time
import types
import unittest
import unittest.mock
import urllib.error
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
        self.deal_rows: list[SimpleNamespace] = []
        self._next_deal_ticket = 500
        self._MetaTrader5__conn = SimpleNamespace(eval=self._eval_deals)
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

    def _eval_deals(self, _code: str):
        return list(self.deal_rows)

    def _append_deal(
        self,
        *,
        ticket: int,
        position_id: int,
        symbol: str,
        entry: int,
        volume: float,
        price: float,
        deal_type: int = 1,
        magic: int = 0,
    ) -> None:
        self._next_deal_ticket += 1
        self.deal_rows.append(
            SimpleNamespace(
                ticket=self._next_deal_ticket,
                order=ticket,
                symbol=symbol,
                type=deal_type,
                entry=entry,
                volume=volume,
                price=price,
                profit=0.0,
                commission=0.0,
                swap=0.0,
                position_id=position_id,
                time=int(time.time()),
                magic=magic,
                comment="",
            )
        )

    def account_info(self):
        return SimpleNamespace(
            login=123456,
            server="FundedNext-Demo",
            currency="USD",
            balance=10000.0,
            equity=10000.0,
            margin=0.0,
            margin_free=10000.0,
            leverage=100,
            margin_mode=0,
            trade_allowed=True,
            trade_expert=True,
        )

    def terminal_info(self):
        return SimpleNamespace(
            connected=True,
            trade_allowed=True,
            tradeapi_disabled=False,
            build=5000,
        )

    def version(self):
        return (5, 5000, "2024")

    def order_check(self, request: dict):
        if not hasattr(self, "order_checks"):
            self.order_checks = []
        self.order_checks.append(request)
        return SimpleNamespace(retcode=0, comment="Done")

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

    def symbols_get(self):
        return (SimpleNamespace(name="BTCUSDm", visible=True, trade_mode=4),)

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
            trade_mode=4,
        )

    def positions_get(self):
        return self.positions

    def order_send(self, request: dict):
        self.orders_sent.append(request)
        action = request.get("action")
        if action == bridge.TRADE_ACTION_SLTP:
            ticket = int(request.get("position", 0))
            for position in self.positions or []:
                if int(position.ticket) == ticket:
                    position.sl = float(request["sl"])
                    position.tp = float(request["tp"])
            return SimpleNamespace(
                retcode=10009, order=ticket, price=0.0, comment="done"
            )
        if action == bridge.TRADE_ACTION_DEAL and "position" in request:
            ticket = int(request["position"])
            position = next(
                (item for item in (self.positions or []) if int(item.ticket) == ticket),
                None,
            )
            volume = float(request.get("volume", 0.0))
            price = float(request.get("price", 0.0))
            if position is not None:
                self.positions = [
                    item for item in self.positions if int(item.ticket) != ticket
                ]
                self._append_deal(
                    ticket=ticket,
                    position_id=ticket,
                    symbol=str(position.symbol),
                    entry=1,
                    volume=volume,
                    price=price,
                    magic=int(getattr(position, "magic", 0) or 0),
                )
            return SimpleNamespace(
                retcode=10009,
                order=ticket,
                price=price,
                volume=volume,
                comment="done",
            )
        return SimpleNamespace(
            retcode=10009,
            order=99,
            price=float(request.get("price", 0.0)),
            comment="done",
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

    def test_symbol_payload_includes_runtime_volume_swap_and_tick_fields(self) -> None:
        row = bridge.symbol_payload(FakeClient(), "BTCUSDm")
        self.assertEqual(row["volume_min"], 0.01)
        self.assertEqual(row["volume_max"], 100.0)
        self.assertEqual(row["volume_step"], 0.01)
        self.assertEqual(row["swap_long"], -12.5)
        self.assertEqual(row["swap_short"], -5.0)
        self.assertEqual(row["digits"], 2)
        self.assertEqual(row["tick_size"], 0.01)
        self.assertEqual(row["tick_value"], 0.01)

    def test_symbol_payload_verifies_tick_value_and_margin_for_standard_and_cent(
        self,
    ) -> None:
        # QuantTekel USTEC.k: reports tick_value=0.01 while order_calc_profit proves 0.10.
        qt_client = FakeClient()
        qt_client.symbol_info = lambda _name: SimpleNamespace(
            name="USTEC.k",
            description="NAS 100 Index",
            trade_contract_size=10.0,
            trade_tick_size=0.01,
            trade_tick_value=0.01,
            volume_min=0.01,
            volume_max=100.0,
            volume_step=0.01,
            digits=2,
            filling_mode=3,
            swap_long=-594.25,
            swap_short=96.25,
        )
        qt_client.symbol_info_tick = lambda _name: SimpleNamespace(
            bid=27734.38, ask=27736.45, time=1798449353
        )
        qt_client.order_calc_profit = lambda side, sym, vol, op, cp: (
            100.0 if side == 0 and sym == "USTEC.k" and vol == 1.0 else None
        )
        qt_client.order_calc_margin = lambda side, sym, vol, price: 18579.98
        qt_row = bridge.symbol_payload(qt_client, "USTEC.k")
        self.assertAlmostEqual(qt_row["tick_value"], 0.1, places=6)
        self.assertAlmostEqual(qt_row["margin_per_lot"], 18579.98, places=2)

        # Cent account USTEC.c: order_calc_profit returns USC directly; sell fallback works too.
        cent_client = FakeClient()
        cent_client.symbol_info = lambda _name: SimpleNamespace(
            name="USTEC.c",
            description="US Tech 100 Cent",
            trade_contract_size=1.0,
            trade_tick_size=0.01,
            trade_tick_value=0.01,
            volume_min=0.01,
            volume_max=100.0,
            volume_step=0.01,
            digits=2,
            filling_mode=3,
            swap_long=0.0,
            swap_short=0.0,
        )
        cent_client.symbol_info_tick = lambda _name: SimpleNamespace(
            bid=27734.0, ask=27735.0, time=1798449353
        )
        cent_client.order_calc_profit = lambda side, sym, vol, op, cp: (
            10.0 if side == 1 else None
        )
        cent_client.order_calc_margin = lambda side, sym, vol, price: 110.79
        cent_row = bridge.symbol_payload(cent_client, "USTEC.c")
        self.assertAlmostEqual(cent_row["tick_value"], 0.01, places=6)
        self.assertAlmostEqual(cent_row["margin_per_lot"], 110.79, places=2)

        # Closed quote falls back to reported tick_value and omits margin_per_lot.
        closed_client = FakeClient()
        closed_client.symbol_info_tick = lambda _name: SimpleNamespace(
            bid=0.0, ask=0.0, time=0
        )
        closed_client.order_calc_profit = lambda *args: 999.0
        closed_client.order_calc_margin = lambda *args: 999.0
        closed_row = bridge.symbol_payload(closed_client, "BTCUSDm")
        self.assertEqual(closed_row["tick_value"], 0.01)
        self.assertNotIn("margin_per_lot", closed_row)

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
                "volume": 0.05,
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


def _order_body(**overrides):
    body = {
        "symbol": "BTCUSDm",
        "side": "buy",
        "volume": 0.01,
        "sl": 89000.0,
        "tp": 92000.0,
    }
    body.update(overrides)
    return body


class RetcodeContractTests(unittest.TestCase):
    def test_order_non_done_retcodes_reject_or_ambiguous(self) -> None:
        for retcode in (10014, 10016, 10018, 10006, 10046):
            with self.subTest(retcode=retcode):
                client = FakeClient()
                client.order_send = lambda request, rc=retcode: SimpleNamespace(
                    retcode=rc,
                    order=0,
                    price=0.0,
                    comment=f"broker says {rc}",
                )
                with self.assertRaises(bridge.DefiniteRejection) as ctx:
                    bridge.order_payload(client, _order_body())
                self.assertIn(str(retcode), str(ctx.exception))
                self.assertIn(f"broker says {retcode}", str(ctx.exception))
                self.assertNotIsInstance(ctx.exception, bridge.AmbiguousExecution)

        client = FakeClient()
        client.order_send = lambda _request: SimpleNamespace(
            retcode=10010, order=0, price=0.0, comment="placed pending"
        )
        with self.assertRaises(bridge.AmbiguousExecution) as ctx:
            bridge.order_payload(client, _order_body())
        self.assertIn("10010", str(ctx.exception))

        for retcode in (10011, 10012, 10031, 10099):
            with self.subTest(ambiguous_retcode=retcode):
                client = FakeClient()
                client.order_send = lambda request, rc=retcode: SimpleNamespace(
                    retcode=rc,
                    order=0,
                    price=0.0,
                    comment=f"unknown outcome {rc}",
                )
                with self.assertRaises(bridge.AmbiguousExecution) as ctx:
                    bridge.order_payload(client, _order_body())
                self.assertIn(str(retcode), str(ctx.exception))
                self.assertNotIsInstance(ctx.exception, bridge.BrokerRejected)

    def test_order_done_requires_ticket_price_and_volume_evidence(self) -> None:
        client = FakeClient()
        client.order_send = lambda _request: SimpleNamespace(
            retcode=10009, order=0, price=0.0, comment="no evidence"
        )
        with self.assertRaises(bridge.AmbiguousExecution):
            bridge.order_payload(client, _order_body())

        client = FakeClient()
        client.order_send = lambda request: SimpleNamespace(
            retcode=10009,
            order=77,
            price=float(request["price"]),
            volume=0.02,
            comment="partial fill",
        )
        with self.assertRaises(bridge.AmbiguousExecution) as ctx:
            bridge.order_payload(client, _order_body())
        self.assertIn("volume evidence mismatch", str(ctx.exception))

    def test_close_non_done_retcodes_reject_or_ambiguous(self) -> None:
        for retcode in (10014, 10016, 10018, 10006, 10046):
            with self.subTest(retcode=retcode):
                client = FakeClient()
                client.order_send = lambda request, rc=retcode: SimpleNamespace(
                    retcode=rc,
                    order=0,
                    price=0.0,
                    comment=f"close rejected {rc}",
                )
                with self.assertRaises(bridge.DefiniteRejection) as ctx:
                    bridge.close_payload(client, {"ticket": 42})
                self.assertIn(str(retcode), str(ctx.exception))
                self.assertIn("close rejected", str(ctx.exception))

        client = FakeClient()
        client.order_send = lambda _request: SimpleNamespace(
            retcode=10010, order=0, price=0.0, comment="placed pending"
        )
        with self.assertRaises(bridge.AmbiguousExecution):
            bridge.close_payload(client, {"ticket": 42})
        for retcode in (10011, 10012, 10031):
            with self.subTest(ambiguous_retcode=retcode):
                client = FakeClient()
                client.order_send = lambda request, rc=retcode: SimpleNamespace(
                    retcode=rc,
                    order=0,
                    price=0.0,
                    comment=f"unknown close outcome {rc}",
                )
                with self.assertRaises(bridge.AmbiguousExecution) as ctx:
                    bridge.close_payload(client, {"ticket": 42})
                self.assertNotIsInstance(ctx.exception, bridge.BrokerRejected)

    def test_modify_non_done_retcodes_reject_or_ambiguous(self) -> None:
        for retcode in (10014, 10016, 10018, 10006, 10046):
            with self.subTest(retcode=retcode):
                client = FakeClient()
                client.order_send = lambda request, rc=retcode: SimpleNamespace(
                    retcode=rc,
                    order=0,
                    price=0.0,
                    comment=f"modify rejected {rc}",
                )
                with self.assertRaises(bridge.DefiniteRejection) as ctx:
                    bridge.modify_payload(client, {"ticket": 42, "sl": 90000.0})
                self.assertIn(str(retcode), str(ctx.exception))
                self.assertIn("modify rejected", str(ctx.exception))

        client = FakeClient()
        client.order_send = lambda _request: SimpleNamespace(
            retcode=10010, order=0, price=0.0, comment="placed pending"
        )
        with self.assertRaises(bridge.AmbiguousExecution):
            bridge.modify_payload(client, {"ticket": 42, "sl": 90000.0})
        for retcode in (10011, 10012, 10031):
            with self.subTest(ambiguous_retcode=retcode):
                client = FakeClient()
                client.order_send = lambda request, rc=retcode: SimpleNamespace(
                    retcode=rc,
                    order=0,
                    price=0.0,
                    comment=f"unknown modify outcome {rc}",
                )
                with self.assertRaises(bridge.AmbiguousExecution) as ctx:
                    bridge.modify_payload(client, {"ticket": 42, "sl": 90000.0})
                self.assertNotIsInstance(ctx.exception, bridge.BrokerRejected)

    def test_close_never_invents_request_price_when_result_price_zero(self) -> None:
        client = FakeClient()
        requested = {}

        def close_without_deal(request):
            requested["price"] = request["price"]
            client.positions = []
            return SimpleNamespace(retcode=10009, order=42, price=0.0, comment="done")

        client.order_send = close_without_deal
        with (
            unittest.mock.patch.object(bridge, "GUI_CONFIRM_TIMEOUT", 0.03),
            unittest.mock.patch.object(bridge, "GUI_POLL_INTERVAL", 0.005),
            self.assertRaises(bridge.AmbiguousExecution),
        ):
            bridge.close_payload(client, {"ticket": 42})
        self.assertIn("price", requested)

        client2 = FakeClient()

        def close_with_deal(request):
            client2.positions = []
            client2._append_deal(
                ticket=42,
                position_id=42,
                symbol="BTCUSDm",
                entry=1,
                volume=0.05,
                price=90321.5,
            )
            return SimpleNamespace(retcode=10009, order=42, price=0.0, comment="done")

        client2.order_send = close_with_deal
        with (
            unittest.mock.patch.object(bridge, "GUI_CONFIRM_TIMEOUT", 0.05),
            unittest.mock.patch.object(bridge, "GUI_POLL_INTERVAL", 0.005),
        ):
            res = bridge.close_payload(client2, {"ticket": 42})
        self.assertEqual(res["price"], 90321.5)

    def test_close_accepts_out_inout_and_out_by_deals(self) -> None:
        for entry in (1, 2, 3):
            with self.subTest(entry=entry):
                client = FakeClient()

                def close_with_entry(request, ent=entry, c=client):
                    c.positions = []
                    c._append_deal(
                        ticket=42,
                        position_id=42,
                        symbol="BTCUSDm",
                        entry=ent,
                        volume=0.05,
                        price=91000.0 + ent,
                    )
                    return SimpleNamespace(
                        retcode=10009, order=42, price=0.0, comment="done"
                    )

                client.order_send = close_with_entry
                with (
                    unittest.mock.patch.object(bridge, "GUI_CONFIRM_TIMEOUT", 0.05),
                    unittest.mock.patch.object(bridge, "GUI_POLL_INTERVAL", 0.005),
                ):
                    res = bridge.close_payload(client, {"ticket": 42})
                self.assertEqual(res["price"], 91000.0 + entry)

        client = FakeClient()

        def close_with_in_deal(_request):
            client.positions = []
            client._append_deal(
                ticket=42,
                position_id=42,
                symbol="BTCUSDm",
                entry=0,
                volume=0.05,
                price=90000.0,
            )
            return SimpleNamespace(retcode=10009, order=42, price=0.0, comment="done")

        client.order_send = close_with_in_deal
        with (
            unittest.mock.patch.object(bridge, "GUI_CONFIRM_TIMEOUT", 0.03),
            unittest.mock.patch.object(bridge, "GUI_POLL_INTERVAL", 0.005),
            self.assertRaises(bridge.AmbiguousExecution),
        ):
            bridge.close_payload(client, {"ticket": 42})

    def test_close_requires_matching_deal_volume(self) -> None:
        client = FakeClient()

        def close_wrong_volume(_request):
            client.positions = []
            client._append_deal(
                ticket=42,
                position_id=42,
                symbol="BTCUSDm",
                entry=1,
                volume=0.04,
                price=90000.0,
            )
            return SimpleNamespace(retcode=10009, order=42, price=0.0, comment="done")

        client.order_send = close_wrong_volume
        with (
            unittest.mock.patch.object(bridge, "GUI_CONFIRM_TIMEOUT", 0.03),
            unittest.mock.patch.object(bridge, "GUI_POLL_INTERVAL", 0.005),
            self.assertRaises(bridge.AmbiguousExecution),
        ):
            bridge.close_payload(client, {"ticket": 42})

    def test_close_deal_lookup_retries_transient_transport_errors(self) -> None:
        client = FakeClient()

        def fake_gui(path, payload=None, timeout=None):
            client.positions = []
            return {"ok": True}

        deals = [
            {
                "ticket": 500,
                "position": 42,
                "entry": 2,
                "volume": 0.05,
                "price": 90005.0,
                "time": int(time.time()),
            }
        ]
        with (
            unittest.mock.patch.object(bridge, "_gui_call", side_effect=fake_gui),
            unittest.mock.patch.object(
                bridge, "deals_payload", side_effect=[RuntimeError("eof"), deals]
            ),
            unittest.mock.patch.object(bridge, "GUI_CONFIRM_TIMEOUT", 0.4),
            unittest.mock.patch.object(bridge, "GUI_POLL_INTERVAL", 0.005),
        ):
            res = bridge.close_payload_gui(client, {"ticket": 42})
        self.assertEqual(res["price"], 90005.0)

        client2 = FakeClient()

        def fake_gui2(path, payload=None, timeout=None):
            client2.positions = []
            return {"ok": True}

        with (
            unittest.mock.patch.object(bridge, "_gui_call", side_effect=fake_gui2),
            unittest.mock.patch.object(
                bridge, "deals_payload", side_effect=RuntimeError("eof")
            ),
            unittest.mock.patch.object(bridge, "GUI_CONFIRM_TIMEOUT", 0.05),
            unittest.mock.patch.object(bridge, "GUI_POLL_INTERVAL", 0.005),
            self.assertRaises(bridge.AmbiguousExecution),
        ):
            bridge.close_payload_gui(client2, {"ticket": 42})

    def test_modify_requires_position_readback_confirmation(self) -> None:
        client = FakeClient()
        client.order_send = lambda _request: SimpleNamespace(
            retcode=10009, order=42, price=0.0, comment="done"
        )
        with (
            unittest.mock.patch.object(bridge, "GUI_CONFIRM_TIMEOUT", 0.03),
            unittest.mock.patch.object(bridge, "GUI_POLL_INTERVAL", 0.005),
            self.assertRaisesRegex(bridge.AmbiguousExecution, "modify not confirmed"),
        ):
            bridge.modify_payload(client, {"ticket": 42, "sl": 90000.0})

        client2 = FakeClient()
        client2.order_send = lambda _request: SimpleNamespace(
            retcode=10009, order=999, price=0.0, comment="wrong ticket"
        )
        with self.assertRaises(bridge.AmbiguousExecution) as ctx:
            bridge.modify_payload(client2, {"ticket": 42, "sl": 90000.0})
        self.assertIn("invalid evidence", str(ctx.exception))

    def test_volume_validation_rejects_bad_volume_before_send(self) -> None:
        for volume in (0, -0.01, 0.001, 0.015, 101.0):
            with self.subTest(volume=volume):
                client = FakeClient()
                with self.assertRaises(ValueError):
                    bridge.order_payload(client, _order_body(volume=volume))
                self.assertEqual(client.orders_sent, [])

        self.assertEqual(bridge._format_volume(0.3, 0.1), "0.3")
        self.assertEqual(bridge._format_volume(0.01, 0.01), "0.01")
        with self.assertRaises(ValueError):
            bridge._format_volume(0.015, 0.01)

        with (
            unittest.mock.patch.object(bridge, "_gui_call") as gui_call,
            self.assertRaises(ValueError),
        ):
            bridge.order_payload_gui(FakeClient(), _order_body(volume=0.015))
        gui_call.assert_not_called()


class GuiContractTests(unittest.TestCase):
    def test_gui_order_rejects_partial_fill_and_extra_positions(self) -> None:
        client = FakeClient()
        client.positions = []

        def fake_gui(path, payload=None, timeout=None):
            if path == "/order":
                client.positions = [
                    SimpleNamespace(
                        ticket=7,
                        symbol="BTCUSDm",
                        type=0,
                        volume=0.02,
                        price_open=90010.0,
                        sl=89000.0,
                        tp=92000.0,
                        magic=0,
                        comment="",
                    )
                ]
            return {"ok": True}

        with (
            unittest.mock.patch.object(bridge, "_gui_call", side_effect=fake_gui),
            self.assertRaisesRegex(bridge.AmbiguousExecution, "volume mismatch"),
        ):
            bridge.order_payload_gui(client, _order_body())

        client2 = FakeClient()
        client2.positions = []

        def fake_gui_two(path, payload=None, timeout=None):
            if path == "/order":
                client2.positions = [
                    SimpleNamespace(
                        ticket=8,
                        symbol="BTCUSDm",
                        type=0,
                        volume=0.01,
                        price_open=90010.0,
                        sl=89000.0,
                        tp=92000.0,
                        magic=0,
                        comment="",
                    ),
                    SimpleNamespace(
                        ticket=9,
                        symbol="BTCUSDm",
                        type=0,
                        volume=0.01,
                        price_open=90010.0,
                        sl=89000.0,
                        tp=92000.0,
                        magic=0,
                        comment="",
                    ),
                ]
            return {"ok": True}

        with (
            unittest.mock.patch.object(bridge, "_gui_call", side_effect=fake_gui_two),
            self.assertRaisesRegex(bridge.AmbiguousExecution, "multiple new positions"),
        ):
            bridge.order_payload_gui(client2, _order_body())

    def test_gui_order_sets_deadline_and_does_not_hold_rpyc_lock(self) -> None:
        client = FakeClient()
        client.positions = []
        captured = {}

        def fake_gui(path, payload=None, timeout=None):
            if path == "/order":
                acquired = bridge._RPYC_LOCK.acquire(timeout=0.2)
                captured["lock_acquired"] = acquired
                if acquired:
                    bridge._RPYC_LOCK.release()
                captured["deadline_ms"] = bridge._CALL_DEADLINE_MS.get()
                captured["operation_id"] = bridge._CALL_OPERATION_ID.get()
                captured["timeout"] = timeout
                client.positions = [
                    SimpleNamespace(
                        ticket=55,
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
            return {"ok": True, "latency_ms": 4.0}

        before_ms = time.time() * 1000.0
        with unittest.mock.patch.object(bridge, "_gui_call", side_effect=fake_gui):
            res = bridge.order_payload_gui(client, _order_body())
        after_ms = time.time() * 1000.0
        self.assertTrue(captured["lock_acquired"])
        self.assertIsNotNone(captured["deadline_ms"])
        self.assertGreater(captured["deadline_ms"], before_ms)
        self.assertLessEqual(
            captured["deadline_ms"],
            after_ms + bridge.GUI_TIMEOUT * 1000.0,
        )
        self.assertTrue(captured["operation_id"])
        self.assertLessEqual(captured["timeout"], bridge.GUI_TIMEOUT)
        self.assertEqual(res["volume"], 0.01)

    def test_gui_order_expired_deadline_never_calls_gui_agent(self) -> None:
        client = FakeClient()
        token = bridge._REQUEST_DEADLINE_MS.set(int(time.time() * 1000) - 1000)
        try:
            with (
                unittest.mock.patch.object(bridge, "_gui_call") as gui_call,
                self.assertRaises(bridge.DefiniteRejection),
            ):
                bridge.order_payload_gui(client, _order_body())
            gui_call.assert_not_called()
        finally:
            bridge._REQUEST_DEADLINE_MS.reset(token)

    def test_gui_order_fails_fast_on_error_dialog(self) -> None:
        client = FakeClient()
        client.positions = []
        calls = []

        def fake_gui(path, payload=None, timeout=None):
            calls.append(path)
            if path == "/status":
                return {
                    "ok": True,
                    "dialogs": [
                        {
                            "category": "error",
                            "title": "Alert",
                            "text": "Not enough money",
                        }
                    ],
                }
            return {"ok": True}

        started = time.monotonic()
        with (
            unittest.mock.patch.object(bridge, "_gui_call", side_effect=fake_gui),
            unittest.mock.patch.object(bridge, "GUI_CONFIRM_TIMEOUT", 2.0),
            unittest.mock.patch.object(bridge, "GUI_POLL_INTERVAL", 0.005),
            self.assertRaises(bridge.DefiniteRejection) as ctx,
        ):
            bridge.order_payload_gui(client, _order_body())
        elapsed = time.monotonic() - started
        self.assertIn("Not enough money", str(ctx.exception))
        self.assertLess(elapsed, 1.0)
        self.assertIn("/status", calls)

    def test_gui_close_and_modify_validate_before_gui_call(self) -> None:
        with unittest.mock.patch.object(bridge, "_gui_call") as gui_call:
            with self.assertRaises(ValueError):
                bridge.close_payload_gui(FakeClient(), {"ticket": 0})
            with self.assertRaises(ValueError):
                bridge.modify_payload_gui(FakeClient(), {"ticket": 42, "sl": -1.0})
            gui_call.assert_not_called()


class _FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self._body


class GuiCallHttpTests(unittest.TestCase):
    def test_gui_call_http_error_classification(self) -> None:
        def error(code, payload):
            return urllib.error.HTTPError(
                "http://gui/order",
                code,
                "error",
                {},
                io.BytesIO(json.dumps(payload).encode()),
            )

        with (
            unittest.mock.patch.object(
                bridge.urllib.request,
                "urlopen",
                side_effect=error(
                    400,
                    {
                        "ok": False,
                        "error": "bad volume",
                        "submitted": False,
                        "rejected": False,
                    },
                ),
            ),
            self.assertRaises(bridge.DefiniteRejection) as ctx,
        ):
            bridge._gui_call("/order", {"symbol": "BTCUSDm"})
        self.assertIn("bad volume", str(ctx.exception))

        with (
            unittest.mock.patch.object(
                bridge.urllib.request,
                "urlopen",
                side_effect=error(
                    422,
                    {
                        "ok": False,
                        "error": "broker rejected",
                        "submitted": True,
                        "rejected": True,
                    },
                ),
            ),
            self.assertRaises(bridge.DefiniteRejection),
        ):
            bridge._gui_call("/order", {"symbol": "BTCUSDm"})

        with (
            unittest.mock.patch.object(
                bridge.urllib.request,
                "urlopen",
                side_effect=error(
                    503,
                    {
                        "ok": False,
                        "error": "outcome unknown",
                        "submitted": True,
                        "ambiguous": True,
                    },
                ),
            ),
            self.assertRaises(bridge.AmbiguousExecution),
        ):
            bridge._gui_call("/order", {"symbol": "BTCUSDm"})

        with (
            unittest.mock.patch.object(
                bridge.urllib.request, "urlopen", side_effect=TimeoutError("slow")
            ),
            self.assertRaises(bridge.AmbiguousExecution),
        ):
            bridge._gui_call("/order", {"symbol": "BTCUSDm"})

        with (
            unittest.mock.patch.object(
                bridge.urllib.request, "urlopen", side_effect=TimeoutError("slow")
            ),
            self.assertRaises(bridge.TransientFailure),
        ):
            bridge._gui_call("/healthz")

    def test_gui_call_propagates_deadline_and_operation_headers(self) -> None:
        captured = {}

        def fake_urlopen(req, timeout):
            captured["headers"] = {
                key.lower(): value for key, value in req.headers.items()
            }
            captured["timeout"] = timeout
            return _FakeResponse({"ok": True, "latency_ms": 1.0})

        deadline_token = bridge._CALL_DEADLINE_MS.set(123456789)
        operation_token = bridge._CALL_OPERATION_ID.set("op-123")
        try:
            with unittest.mock.patch.object(
                bridge.urllib.request, "urlopen", side_effect=fake_urlopen
            ):
                out = bridge._gui_call("/healthz", timeout=2.5)
        finally:
            bridge._CALL_DEADLINE_MS.reset(deadline_token)
            bridge._CALL_OPERATION_ID.reset(operation_token)
        self.assertTrue(out["ok"])
        self.assertEqual(captured["headers"]["x-deadline-ms"], "123456789")
        self.assertEqual(captured["headers"]["x-operation-id"], "op-123")
        self.assertEqual(captured["timeout"], 2.5)


class HealthProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._gui = unittest.mock.patch.object(
            bridge, "_gui_call", return_value={"ok": True}
        )
        self._gui.start()
        self.addCleanup(self._gui.stop)

    def test_health_probe_normal_success(self) -> None:
        client = FakeClient()
        with (
            unittest.mock.patch.object(bridge, "TRADING_MODE", "NORMAL"),
            unittest.mock.patch.object(bridge, "connect", return_value=client),
        ):
            out = bridge.health_probe()
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["service"], "bridge")
        self.assertEqual(out["trading_mode"], "NORMAL")

    def test_health_probe_heretic_requires_gui_health(self) -> None:
        with (
            unittest.mock.patch.object(bridge, "TRADING_MODE", "HERETIC"),
            unittest.mock.patch.object(
                bridge,
                "_gui_call",
                side_effect=bridge.TransientFailure("gui down"),
            ),
            self.assertRaises(bridge.TransientFailure),
        ):
            bridge.health_probe()

    def test_health_probe_requires_gui_health_in_normal_mode(self) -> None:
        with (
            unittest.mock.patch.object(bridge, "TRADING_MODE", "NORMAL"),
            unittest.mock.patch.object(
                bridge, "_gui_call", side_effect=bridge.TransientFailure("gui down")
            ),
            self.assertRaisesRegex(bridge.TransientFailure, "gui agent health failed"),
        ):
            bridge.health_probe()

    def test_health_probe_lock_busy_fails(self) -> None:
        class BusyLock:
            def acquire(self, timeout=None):
                return False

            def release(self):
                raise AssertionError("must not release unacquired lock")

        with (
            unittest.mock.patch.object(bridge, "TRADING_MODE", "NORMAL"),
            unittest.mock.patch.object(bridge, "_RPYC_LOCK", BusyLock()),
            self.assertRaisesRegex(bridge.TransientFailure, "rpyc lock busy"),
        ):
            bridge.health_probe()

    def test_health_probe_fails_on_connect_account_and_terminal_errors(self) -> None:
        with (
            unittest.mock.patch.object(bridge, "TRADING_MODE", "NORMAL"),
            unittest.mock.patch.object(
                bridge, "connect", side_effect=RuntimeError("connect failed")
            ),
            self.assertRaises(bridge.TransientFailure),
        ):
            bridge.health_probe()

        account_none = FakeClient()
        account_none.account_info = lambda: None
        with (
            unittest.mock.patch.object(bridge, "TRADING_MODE", "NORMAL"),
            unittest.mock.patch.object(bridge, "connect", return_value=account_none),
            self.assertRaises(bridge.TransientFailure),
        ):
            bridge.health_probe()

        terminal_none = FakeClient()
        terminal_none.terminal_info = lambda: None
        with (
            unittest.mock.patch.object(bridge, "TRADING_MODE", "NORMAL"),
            unittest.mock.patch.object(bridge, "connect", return_value=terminal_none),
            self.assertRaises(bridge.TransientFailure),
        ):
            bridge.health_probe()

        disconnected = FakeClient()
        disconnected.terminal_info = lambda: SimpleNamespace(connected=False)
        with (
            unittest.mock.patch.object(bridge, "TRADING_MODE", "NORMAL"),
            unittest.mock.patch.object(bridge, "connect", return_value=disconnected),
            self.assertRaises(bridge.TransientFailure),
        ):
            bridge.health_probe()


class TimeoutBudgetsAndDstTests(unittest.TestCase):
    def test_validate_timeouts_enforces_core_budget(self) -> None:
        with (
            unittest.mock.patch.object(bridge, "GUI_TIMEOUT", 15.0),
            unittest.mock.patch.object(bridge, "GUI_CONFIRM_TIMEOUT", 6.0),
            unittest.mock.patch.object(bridge, "CORE_BROKER_TIMEOUT", 30.0),
        ):
            bridge.validate_timeouts()
        with (
            unittest.mock.patch.object(bridge, "GUI_TIMEOUT", 25.0),
            unittest.mock.patch.object(bridge, "GUI_CONFIRM_TIMEOUT", 6.0),
            unittest.mock.patch.object(bridge, "CORE_BROKER_TIMEOUT", 30.0),
            self.assertRaises(RuntimeError),
        ):
            bridge.validate_timeouts()

    @unittest.mock.patch.object(bridge, "BROKER_TZ_OFFSET_SECONDS", 7200)
    @unittest.mock.patch.object(
        bridge, "_BROKER_DST_ZONE", ZoneInfo("America/New_York")
    )
    def test_broker_time_spring_forward_gap_saturates_monotonically(self) -> None:
        def wall(month, day, hour, minute):
            return int(datetime(2026, month, day, hour, minute, tzinfo=UTC).timestamp())

        def utc(month, day, hour, minute):
            return int(datetime(2026, month, day, hour, minute, tzinfo=UTC).timestamp())

        transition = utc(3, 8, 7, 0)
        for minute in (0, 1, 30, 59):
            self.assertEqual(bridge._to_utc_epoch(wall(3, 8, 9, minute)), transition)
        self.assertEqual(bridge._to_utc_epoch(wall(3, 8, 8, 59)), utc(3, 8, 6, 59))
        self.assertEqual(bridge._to_utc_epoch(wall(3, 8, 10, 0)), transition)
        sequence = [
            wall(3, 8, 8, 59),
            wall(3, 8, 9, 0),
            wall(3, 8, 9, 30),
            wall(3, 8, 10, 0),
            wall(3, 8, 10, 30),
        ]
        converted = [bridge._to_utc_epoch(item) for item in sequence]
        self.assertEqual(converted, sorted(converted))

    @unittest.mock.patch.object(bridge, "BROKER_TZ_OFFSET_SECONDS", 7200)
    @unittest.mock.patch.object(
        bridge, "_BROKER_DST_ZONE", ZoneInfo("America/New_York")
    )
    def test_broker_time_fall_back_repeated_hour_uses_earlier_utc(self) -> None:
        def wall(month, day, hour, minute):
            return int(datetime(2026, month, day, hour, minute, tzinfo=UTC).timestamp())

        def utc(month, day, hour, minute):
            return int(datetime(2026, month, day, hour, minute, tzinfo=UTC).timestamp())

        self.assertEqual(bridge._to_utc_epoch(wall(11, 1, 8, 0)), utc(11, 1, 5, 0))
        self.assertEqual(bridge._to_utc_epoch(wall(11, 1, 8, 59)), utc(11, 1, 5, 59))
        self.assertEqual(bridge._to_utc_epoch(wall(11, 1, 9, 0)), utc(11, 1, 7, 0))

    @unittest.mock.patch.object(bridge, "BROKER_TZ_OFFSET_SECONDS", 0)
    @unittest.mock.patch.object(
        bridge, "_BROKER_DST_ZONE", ZoneInfo("America/New_York")
    )
    def test_broker_time_zero_standard_offset_with_dst(self) -> None:
        winter = int(datetime(2026, 12, 22, 12, 0, tzinfo=UTC).timestamp())
        summer = int(datetime(2026, 7, 24, 12, 0, tzinfo=UTC).timestamp())
        self.assertEqual(
            bridge._to_utc_epoch(winter),
            int(datetime(2026, 12, 22, 12, 0, tzinfo=UTC).timestamp()),
        )
        self.assertEqual(
            bridge._to_utc_epoch(summer),
            int(datetime(2026, 7, 24, 11, 0, tzinfo=UTC).timestamp()),
        )
        summer_wall = int(datetime(2026, 7, 24, 12, 0, tzinfo=UTC).timestamp())
        self.assertEqual(
            bridge._to_utc_epoch(summer_wall, dst_zone=ZoneInfo("America/New_York")),
            int(datetime(2026, 7, 24, 11, 0, tzinfo=UTC).timestamp()),
        )


class ClientSessionTests(unittest.TestCase):
    def test_session_forwards_methods_for_normal_payloads(self) -> None:
        client = FakeClient()
        with unittest.mock.patch.object(bridge, "connect", return_value=client):
            session = bridge._ClientSession()
        try:
            res = bridge.order_payload(session, _order_body())
        finally:
            session.close()
        self.assertEqual(res["retcode"], 10009)
        self.assertEqual(client.orders_sent[-1]["symbol"], "BTCUSDm")

    def test_session_retries_idempotent_reads_but_never_retries_order_send(
        self,
    ) -> None:
        class FlakyPositions(FakeClient):
            def __init__(self) -> None:
                super().__init__()
                self.position_calls = 0

            def positions_get(self):
                self.position_calls += 1
                if self.position_calls == 1:
                    raise EOFError("dropped")
                return self.positions

        client = FlakyPositions()
        with unittest.mock.patch.object(bridge, "connect", return_value=client):
            session = bridge._ClientSession()
            try:
                rows = session.positions_get()
            finally:
                session.close()
        self.assertEqual(len(rows), 1)
        self.assertEqual(client.position_calls, 2)

        attempts = []

        class EofOnOrder(FakeClient):
            def order_send(self, request):
                attempts.append(request)
                raise EOFError("dropped during send")

        client2 = EofOnOrder()
        with unittest.mock.patch.object(bridge, "connect", return_value=client2):
            session2 = bridge._ClientSession()
        try:
            with self.assertRaises(bridge.AmbiguousExecution):
                bridge.order_payload(session2, _order_body())
        finally:
            session2.close()
        self.assertEqual(len(attempts), 1)


class MultiHostTargetTests(unittest.TestCase):
    def test_request_mt5_target_defaults_and_validates(self) -> None:
        self.assertIsNone(bridge._request_mt5_target({}))
        host, port, gui_url = bridge._request_mt5_target(
            {
                "X-MT5-Host": "hermes-quant-mt5-ftmo",
                "X-MT5-Port": "8001",
                "X-MT5-GUI-Port": "8091",
            }
        )
        self.assertEqual(host, "hermes-quant-mt5-ftmo")
        self.assertEqual(port, 8001)
        self.assertEqual(gui_url, "http://hermes-quant-mt5-ftmo:8091")

        for bad in ("../evil", "mt5:8001", "mt5/path", "mt5 host", ""):
            if bad == "":
                continue
            with self.assertRaises(ValueError):
                bridge._request_mt5_target({"X-MT5-Host": bad})
        with self.assertRaises(ValueError):
            bridge._request_mt5_target({"X-MT5-Host": "mt5-2", "X-MT5-Port": "99999"})

    def test_per_host_locks_are_isolated(self) -> None:
        default_rpyc = bridge._rpyc_lock()
        default_gui = bridge._gui_lock()
        self.assertIs(default_rpyc, bridge._RPYC_LOCK)
        self.assertIs(default_gui, bridge._GUI_LOCK)

        token = bridge._REQUEST_MT5_TARGET.set(
            ("hermes-quant-mt5-acc2", 8001, "http://hermes-quant-mt5-acc2:8091")
        )
        try:
            self.assertIsNot(bridge._rpyc_lock(), bridge._RPYC_LOCK)
            self.assertIsNot(bridge._gui_lock(), bridge._GUI_LOCK)
            self.assertIs(bridge._rpyc_lock(), bridge._rpyc_lock())
        finally:
            bridge._REQUEST_MT5_TARGET.reset(token)

    def test_http_handler_routes_target_host_and_rejects_bad_header(self) -> None:
        seen_targets: list[tuple[str, int, str]] = []

        def fake_health_probe() -> dict:
            seen_targets.append(bridge._current_mt5_target())
            host, _, _ = bridge._current_mt5_target()
            return {"status": "ok", "mt5_host": host}

        server = bridge.ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
        port = server.server_address[1]
        thread = bridge.threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with unittest.mock.patch.object(
                bridge, "health_probe", side_effect=fake_health_probe
            ):
                req = bridge.urllib.request.Request(
                    f"http://127.0.0.1:{port}/healthz",
                    headers={
                        "X-MT5-Host": "hermes-quant-mt5-ftmo",
                        "X-MT5-Port": "8001",
                        "X-MT5-GUI-Port": "8091",
                    },
                )
                with bridge.urllib.request.urlopen(req, timeout=5) as resp:
                    body = bridge.json.loads(resp.read())
                self.assertEqual(body["mt5_host"], "hermes-quant-mt5-ftmo")
                self.assertEqual(
                    seen_targets[-1],
                    (
                        "hermes-quant-mt5-ftmo",
                        8001,
                        "http://hermes-quant-mt5-ftmo:8091",
                    ),
                )

                bad_req = bridge.urllib.request.Request(
                    f"http://127.0.0.1:{port}/healthz",
                    headers={"X-MT5-Host": "bad/host"},
                )
                with self.assertRaises(bridge.urllib.error.HTTPError) as ctx:
                    bridge.urllib.request.urlopen(bad_req, timeout=5)
                self.assertEqual(ctx.exception.code, 400)
                ctx.exception.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


class DryRunHealthTests(unittest.TestCase):
    def test_normal_pass_uses_order_check_and_never_order_send(self) -> None:
        client = FakeClient()
        with (
            unittest.mock.patch.object(bridge, "TRADING_MODE", "NORMAL"),
            unittest.mock.patch.object(bridge, "connect", return_value=client),
        ):
            out = bridge.dry_run_health({"symbol": "BTCUSDm"})
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["mode"], "NORMAL")
        self.assertEqual(out["symbol"], "BTCUSDm")
        self.assertTrue(out["checked_at"].endswith("Z"))
        self.assertEqual(out["error"], "")
        self.assertEqual(
            [check["name"] for check in out["checks"]],
            [
                "rpyc_connection",
                "account_session",
                "algo_trading",
                "symbol_lookup",
                "order_check_dry_run",
            ],
        )
        checks = {check["name"]: check for check in out["checks"]}
        for check in checks.values():
            self.assertTrue(check["ok"], check)
            self.assertEqual(check["status"], "pass")
        self.assertIn("5000", checks["rpyc_connection"]["detail"])
        self.assertIn("123456@FundedNext-Demo", checks["account_session"]["detail"])
        self.assertEqual(client.orders_sent, [])
        self.assertEqual(len(client.order_checks), 1)
        req = client.order_checks[0]
        self.assertEqual(req["action"], bridge.TRADE_ACTION_DEAL)
        self.assertEqual(req["type"], 0)
        self.assertEqual(req["symbol"], "BTCUSDm")
        self.assertEqual(req["volume"], 0.01)
        self.assertEqual(req["price"], 90010.0)
        self.assertEqual(req["type_filling"], bridge.ORDER_FILLING_IOC)

    def test_normal_empty_symbol_resolves_first_visible_symbol(self) -> None:
        client = FakeClient()
        with unittest.mock.patch.object(bridge, "connect", return_value=client):
            out = bridge.dry_run_health({"mode": "NORMAL"})
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["symbol"], "BTCUSDm")
        check = next(c for c in out["checks"] if c["name"] == "symbol_lookup")
        self.assertTrue(check["ok"])
        self.assertIn("BTCUSDm", check["detail"])

    def test_normal_algo_trading_off_fails(self) -> None:
        for terminal, needle in (
            (
                SimpleNamespace(
                    connected=True, trade_allowed=False, tradeapi_disabled=False
                ),
                "trade_allowed=false",
            ),
            (
                SimpleNamespace(
                    connected=True, trade_allowed=True, tradeapi_disabled=True
                ),
                "tradeapi_disabled=true",
            ),
        ):
            client = FakeClient()
            client.terminal_info = lambda terminal=terminal: terminal
            with unittest.mock.patch.object(bridge, "connect", return_value=client):
                out = bridge.dry_run_health({"mode": "NORMAL", "symbol": "BTCUSDm"})
            self.assertFalse(out["ok"])
            checks = {check["name"]: check for check in out["checks"]}
            self.assertFalse(checks["algo_trading"]["ok"])
            self.assertEqual(checks["algo_trading"]["status"], "fail")
            self.assertIn(needle, checks["algo_trading"]["detail"])
            self.assertIn("Algo Trading", checks["algo_trading"]["detail"])
            self.assertIn("algo_trading", out["summary"])
            self.assertIn("algo_trading", out["error"])
            self.assertTrue(checks["order_check_dry_run"]["ok"])
            self.assertEqual(client.orders_sent, [])

    def test_normal_market_closed_is_warning(self) -> None:
        client = FakeClient()
        client.order_check = lambda _request: SimpleNamespace(
            retcode=10018, comment="Market closed"
        )
        with unittest.mock.patch.object(bridge, "connect", return_value=client):
            out = bridge.dry_run_health({"mode": "NORMAL", "symbol": "BTCUSDm"})
        self.assertTrue(out["ok"], out)
        check = next(c for c in out["checks"] if c["name"] == "order_check_dry_run")
        self.assertTrue(check["ok"])
        self.assertEqual(check["status"], "warn")
        self.assertIn("10018", check["detail"])
        self.assertIn("Market closed", check["detail"])
        self.assertIn("warn", out["summary"])
        self.assertEqual(client.orders_sent, [])

    def test_normal_disabled_retcodes_fail(self) -> None:
        for retcode in (10017, 10027):
            client = FakeClient()
            client.order_check = lambda _request, retcode=retcode: SimpleNamespace(
                retcode=retcode, comment="disabled"
            )
            with unittest.mock.patch.object(bridge, "connect", return_value=client):
                out = bridge.dry_run_health({"mode": "NORMAL", "symbol": "BTCUSDm"})
            self.assertFalse(out["ok"])
            check = next(c for c in out["checks"] if c["name"] == "order_check_dry_run")
            self.assertFalse(check["ok"])
            self.assertEqual(check["status"], "fail")
            self.assertIn(str(retcode), check["detail"])
            self.assertIn("disabled", check["detail"])

    def test_heretic_pass_with_algo_trading_off(self) -> None:
        client = FakeClient()
        client.terminal_info = lambda: SimpleNamespace(
            connected=True, trade_allowed=False, tradeapi_disabled=True, build=5000
        )
        account = client.account_info()
        account.trade_expert = False
        client.account_info = lambda: account
        gui_payload = {
            "ok": True,
            "mode": "HERETIC",
            "checks": [
                {
                    "name": "x11_automation",
                    "ok": True,
                    "status": "pass",
                    "detail": "DISPLAY=:0",
                },
                {
                    "name": "win_gui_ready",
                    "ok": True,
                    "status": "pass",
                    "detail": "win-gui ready",
                },
            ],
            "error": "",
        }
        with (
            unittest.mock.patch.object(bridge, "connect", return_value=client),
            unittest.mock.patch.object(
                bridge.urllib.request,
                "urlopen",
                return_value=_FakeResponse(gui_payload),
            ),
        ):
            out = bridge.dry_run_health({"mode": "HERETIC", "symbol": "BTCUSDm"})
        self.assertTrue(out["ok"], out)
        checks = {check["name"]: check for check in out["checks"]}
        self.assertEqual(
            [check["name"] for check in out["checks"]],
            [
                "rpyc_connection",
                "account_session",
                "algo_trading",
                "gui_agent_dry_run",
                "x11_automation",
                "win_gui_ready",
                "symbol_lookup",
            ],
        )
        self.assertTrue(checks["account_session"]["ok"])
        self.assertEqual(checks["algo_trading"]["status"], "skip")
        self.assertTrue(checks["algo_trading"]["ok"])
        self.assertEqual(
            checks["algo_trading"]["detail"], "Not required in HERETIC GUI mode"
        )
        self.assertTrue(checks["gui_agent_dry_run"]["ok"])
        self.assertTrue(checks["x11_automation"]["ok"])
        self.assertTrue(checks["win_gui_ready"]["ok"])
        self.assertTrue(checks["symbol_lookup"]["ok"])
        self.assertEqual(client.orders_sent, [])
        self.assertEqual(getattr(client, "order_checks", []), [])

    def test_heretic_blocking_dialog_fails(self) -> None:
        client = FakeClient()
        gui_payload = {
            "ok": False,
            "mode": "HERETIC",
            "checks": [
                {
                    "name": "win_gui_ready",
                    "ok": False,
                    "status": "fail",
                    "detail": "win-gui /healthz: HTTP 503: blocking dialog(s): Alert",
                }
            ],
            "error": "win_gui_ready: blocking dialog(s): Alert",
        }
        with (
            unittest.mock.patch.object(bridge, "connect", return_value=client),
            unittest.mock.patch.object(
                bridge.urllib.request,
                "urlopen",
                return_value=_FakeResponse(gui_payload),
            ),
        ):
            out = bridge.dry_run_health({"mode": "HERETIC", "symbol": "BTCUSDm"})
        self.assertFalse(out["ok"])
        checks = {check["name"]: check for check in out["checks"]}
        self.assertFalse(checks["gui_agent_dry_run"]["ok"])
        self.assertFalse(checks["win_gui_ready"]["ok"])
        self.assertIn("blocking dialog", checks["win_gui_ready"]["detail"])
        self.assertIn("blocking dialog", out["error"])
        self.assertIn("win_gui_ready", out["error"])

    def test_heretic_gui_agent_unreachable_fails(self) -> None:
        client = FakeClient()
        with (
            unittest.mock.patch.object(bridge, "connect", return_value=client),
            unittest.mock.patch.object(
                bridge.urllib.request,
                "urlopen",
                side_effect=urllib.error.URLError("connection refused"),
            ),
        ):
            out = bridge.dry_run_health({"mode": "HERETIC", "symbol": "BTCUSDm"})
        self.assertFalse(out["ok"])
        check = next(c for c in out["checks"] if c["name"] == "gui_agent_dry_run")
        self.assertFalse(check["ok"])
        self.assertIn("unreachable", check["detail"])
        self.assertIn("gui_agent_dry_run", out["error"])

    def test_dry_run_health_rejects_invalid_mode(self) -> None:
        with self.assertRaisesRegex(ValueError, "invalid trading mode"):
            bridge.dry_run_health({"mode": "YOLO"})

    def test_normal_order_check_uses_rpyc_conn_eval_for_mt5linux(self) -> None:
        eval_calls: list[str] = []

        class _FakeConn:
            def eval(self, code: str):
                eval_calls.append(code)
                return types.SimpleNamespace(retcode=0, comment="Done")

        class _Mt5LinuxClient(FakeClient):
            __module__ = "mt5linux"

        client = _Mt5LinuxClient()
        client._MetaTrader5__conn = _FakeConn()
        with unittest.mock.patch.object(bridge, "connect", return_value=client):
            out = bridge.dry_run_health({"mode": "NORMAL", "symbol": "BTCUSDm"})
        self.assertTrue(out["ok"])
        self.assertEqual(len(eval_calls), 1)
        self.assertTrue(eval_calls[0].startswith("mt5.order_check({"))
        self.assertIn("'type_time': 0", eval_calls[0])
        self.assertEqual(client.orders_sent, [])

    def test_dry_run_http_route_forwards_body_and_target(self) -> None:
        captured: dict = {}

        def fake_dry_run(body: dict) -> dict:
            captured["body"] = body
            captured["target"] = bridge._current_mt5_target()
            return {
                "ok": False,
                "mode": "NORMAL",
                "symbol": "XAUUSD",
                "checked_at": "2026-01-01T00:00:00Z",
                "summary": "1 of 1 checks failed: algo_trading",
                "error": "algo_trading: Algo Trading is disabled",
                "checks": [
                    {
                        "name": "algo_trading",
                        "ok": False,
                        "status": "fail",
                        "detail": "Algo Trading is disabled",
                    }
                ],
            }

        server = bridge.ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
        port = server.server_address[1]
        thread = bridge.threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with unittest.mock.patch.object(
                bridge, "dry_run_health", side_effect=fake_dry_run
            ):
                req = bridge.urllib.request.Request(
                    f"http://127.0.0.1:{port}/health/dry-run",
                    data=bridge.json.dumps(
                        {"mode": "NORMAL", "symbol": "XAUUSD"}
                    ).encode(),
                    method="POST",
                    headers={
                        "Content-Type": "application/json",
                        "X-MT5-Host": "hermes-quant-mt5-ftmo",
                        "X-MT5-Port": "8001",
                        "X-MT5-GUI-Port": "8091",
                    },
                )
                with bridge.urllib.request.urlopen(req, timeout=5) as resp:
                    status = resp.status
                    body = bridge.json.loads(resp.read())
            self.assertEqual(status, 200)
            self.assertFalse(body["ok"])
            self.assertEqual(body["error"], "algo_trading: Algo Trading is disabled")
            self.assertEqual(captured["body"], {"mode": "NORMAL", "symbol": "XAUUSD"})
            self.assertEqual(
                captured["target"],
                (
                    "hermes-quant-mt5-ftmo",
                    8001,
                    "http://hermes-quant-mt5-ftmo:8091",
                ),
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
