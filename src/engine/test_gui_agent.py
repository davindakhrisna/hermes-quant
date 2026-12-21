"""Unit tests for the MT5 GUI agent parsers and helper delegation."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gui_agent
from gui_agent import Geometry, Token


def token(
    text: str, left: float, top: float, width: float = 50.0, height: float = 14.0
) -> Token:
    return Token(text, left, top, left + width, top + height)


class ParserTests(unittest.TestCase):
    def test_parse_tsv_maps_scaled_coordinates_into_screen_space(self) -> None:
        geom = Geometry(100, 50, 500, 400)
        tsv = (
            "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\t"
            "left\ttop\twidth\theight\tconf\ttext\n"
            "5\t1\t1\t1\t1\t1\t20\t40\t100\t30\t90\tSymbol:\n"
            "5\t1\t1\t1\t1\t2\t300\t40\t80\t30\t90\tEURUSD"
        )
        rows = gui_agent.parse_tsv(tsv, geom, 2.0)
        self.assertEqual([row.text for row in rows], ["Symbol:", "EURUSD"])
        self.assertEqual(rows[0].left, 110.0)
        self.assertEqual(rows[0].top, 70.0)
        self.assertEqual(rows[1].x, 270.0)

    def test_find_ticket_matches_exact_and_split_ocr_tokens(self) -> None:
        rows = [
            token("Ticket", 100, 200),
            token("17009709", 200, 220),
            token("1700", 200, 260, 40),
            token("9709", 240, 260, 40),
        ]
        self.assertEqual(gui_agent.find_ticket(rows, 17009709).y, 227.0)
        self.assertEqual(gui_agent.find_ticket(rows, 17009709).x, 225.0)
        split = gui_agent.find_ticket([rows[2], rows[3]], 17009709)
        self.assertGreaterEqual(split.x, 220.0)
        with self.assertRaises(gui_agent.GuiError):
            gui_agent.find_ticket(rows, 555)


class DelegationTests(unittest.TestCase):
    class FakeDriver(gui_agent.GuiDriver):
        def __init__(self) -> None:
            super().__init__()
            self.opened: list[tuple[int, str]] = []
            self.focused: list[int] = []
            self.dismissed = 0

        def geometry(self, wid: int) -> Geometry:
            return Geometry(100, 100, 963, 419)

        def focus(self, wid: int) -> None:
            self.focused.append(wid)

        def _open_position_dialog(self, ticket: int, menu_word: str) -> int:
            self.opened.append((ticket, menu_word))
            return 42

        def _dismiss_safely(self) -> None:
            self.dismissed += 1

    def test_order_delegates_to_win_gui_with_formatted_fields(self) -> None:
        driver = self.FakeDriver()
        calls: list[tuple[str, dict]] = []

        def fake_call(path: str, payload=None):
            calls.append((path, payload or {}))
            return {"ok": True, "latency_ms": 12.3}

        with mock.patch.object(gui_agent, "win_gui_call", side_effect=fake_call):
            result = driver.order(
                {
                    "symbol": "BTCUSDm",
                    "side": "buy",
                    "volume": "0.01",
                    "sl": "44100.00",
                    "tp": "46100.00",
                }
            )
        self.assertTrue(result["ok"])
        self.assertEqual(calls[-1][0], "/order")
        self.assertEqual(
            calls[-1][1],
            {
                "symbol": "BTCUSDm",
                "side": "buy",
                "volume": "0.01",
                "sl": "44100.00",
                "tp": "46100.00",
            },
        )

    def test_modify_delegates_after_opening_position_dialog(self) -> None:
        driver = self.FakeDriver()
        calls: list[tuple[str, dict]] = []

        def fake_call(path: str, payload=None):
            calls.append((path, payload or {}))
            return {"ok": True, "latency_ms": 5.0}

        with mock.patch.object(gui_agent, "win_gui_call", side_effect=fake_call):
            result = driver.modify(
                {
                    "ticket": 42,
                    "sl": "44500.00",
                    "tp": "46300.00",
                    "current_sl": 44400.0,
                    "current_tp": 46200.0,
                    "current_sl_text": "44400.00",
                    "current_tp_text": "46200.00",
                }
            )
        self.assertTrue(result["ok"])
        self.assertEqual(driver.opened, [(42, "modify")])
        self.assertEqual(calls[-1][0], "/modify_position")
        payload = calls[-1][1]
        self.assertEqual(payload["ticket"], 42)
        self.assertEqual(payload["sl"], "44500.00")
        self.assertEqual(payload["current_sl_text"], "44400.00")
        self.assertEqual(driver.dismissed, 0)

    def test_modify_failure_dismisses_dialog(self) -> None:
        driver = self.FakeDriver()

        with (
            mock.patch.object(
                gui_agent,
                "win_gui_call",
                side_effect=gui_agent.GuiError("mismatch"),
            ),
            self.assertRaises(gui_agent.GuiError),
        ):
            driver.modify(
                {
                    "ticket": 42,
                    "sl": "44500.00",
                    "tp": "46300.00",
                    "current_sl": 44400.0,
                    "current_tp": 46200.0,
                }
            )
        self.assertEqual(driver.dismissed, 1)

    def test_close_delegates_and_warmup_requires_symbol(self) -> None:
        driver = self.FakeDriver()
        calls: list[tuple[str, dict]] = []

        def fake_call(path: str, payload=None):
            calls.append((path, payload or {}))
            return {"ok": True, "latency_ms": 4.0}

        with mock.patch.object(gui_agent, "win_gui_call", side_effect=fake_call):
            result = driver.close({"ticket": 42, "volume": "0.01"})
            warm = driver.warmup({"symbol": "BTCUSDm"})
            with self.assertRaises(gui_agent.GuiError):
                driver.warmup({})
        self.assertTrue(result["ok"])
        self.assertTrue(warm["ok"])
        self.assertEqual(driver.opened, [(42, "close")])
        self.assertEqual(
            calls[0], ("/close_position", {"ticket": 42, "volume": "0.01"})
        )
        self.assertEqual(calls[1], ("/warmup", {"symbol": "BTCUSDm"}))

    def test_clear_dialogs_dismisses_via_win_helper_then_focuses_main(self) -> None:
        driver = self.FakeDriver()
        calls: list[str] = []
        with mock.patch.object(
            gui_agent,
            "win_gui_call",
            side_effect=lambda path, payload=None: (calls.append(path), {"ok": True})[
                1
            ],
        ):
            driver.clear_dialogs(7)
        self.assertEqual(calls, ["/dismiss"])
        self.assertEqual(driver.focused, [7])


if __name__ == "__main__":
    unittest.main()


class PositionDialogTests(unittest.TestCase):
    class FakeDriver(gui_agent.GuiDriver):
        def __init__(self, titles, dialogs, ocr_tokens):
            super().__init__()
            self.titles = titles
            self.dialog_queue = list(dialogs)
            self.ocr_tokens = ocr_tokens
            self.locate_calls: list[bool] = []
            self.clicks: list[tuple[float, float, int]] = []
            self.dismissed = 0

        def locate_ticket(self, ticket: int, use_cache: bool = True):
            self.locate_calls.append(use_cache)
            return 7, 200.0, 400.0

        def click(self, x: float, y: float, button: int = 1) -> None:
            self.clicks.append((x, y, button))

        def ocr_box_abs(self, x1: float, y1: float, x2: float, y2: float, psm: int = 11):
            return list(self.ocr_tokens)

        def wait_new_dialog(self, previous: int, timeout: float = 5.0) -> int:
            if not self.dialog_queue:
                raise gui_agent.GuiError("dialog did not open")
            return self.dialog_queue.pop(0)

        def window_name(self, wid: int) -> str:
            return self.titles[wid]

        def _dismiss_safely(self) -> None:
            self.dismissed += 1

    def test_wrong_dialog_ticket_retries_with_fresh_ocr_locate(self) -> None:
        driver = self.FakeDriver(
            titles={
                10: "Position: #999 buy 0.01 BTCUSDm",
                11: "Position: #42 buy 0.01 BTCUSDm",
            },
            dialogs=[10, 11],
            ocr_tokens=[token("Modify", 230, 350, 30, 10)],
        )
        driver._trade_row = (0.2, 0.5)
        driver._menu_offsets["modify"] = (30.0, -50.0)
        dialog = driver._open_position_dialog(42, "modify")
        self.assertEqual(dialog, 11)
        self.assertEqual(driver.locate_calls, [True, False])
        self.assertEqual(driver.dismissed, 1)
        self.assertEqual(driver.clicks[0], (200.0, 400.0, 3))
        self.assertEqual(driver.clicks[1], (230.0, 350.0, 1))
        self.assertEqual(driver.clicks[-1], (245.0, 355.0, 1))

    def test_missing_menu_item_fails_closed_without_opening_dialog(self) -> None:
        driver = self.FakeDriver(titles={}, dialogs=[99], ocr_tokens=[])
        with self.assertRaisesRegex(gui_agent.GuiError, "context menu item"):
            driver._open_position_dialog(42, "modify")
        self.assertEqual(driver.dialog_queue, [99])
        self.assertEqual(driver.dismissed, 2)
        self.assertEqual(
            [button for _x, _y, button in driver.clicks], [3, 3]
        )

    def test_dialog_timeout_fails_closed_after_retry(self) -> None:
        driver = self.FakeDriver(
            titles={},
            dialogs=[],
            ocr_tokens=[token("Close", 230, 350, 30, 10)],
        )
        with self.assertRaisesRegex(gui_agent.GuiError, "dialog did not open"):
            driver._open_position_dialog(42, "close")
        self.assertEqual(driver.dismissed, 2)
        self.assertEqual(len(driver.locate_calls), 2)
