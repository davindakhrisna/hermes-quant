"""Unit tests for the MT5 GUI agent parsers and helper delegation."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import time
import unittest
import urllib.error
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
        self.assertEqual(driver.dismissed, 1)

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

        def ocr_box_abs(
            self, x1: float, y1: float, x2: float, y2: float, psm: int = 11
        ):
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
        self.assertEqual([button for _x, _y, button in driver.clicks], [3, 3])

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

    def test_ticket_42_does_not_match_ticket_420_dialog(self) -> None:
        driver = self.FakeDriver(
            titles={
                10: "Position: #420 buy 0.01 BTCUSDm",
                11: "Position: #42 buy 0.01 BTCUSDm",
            },
            dialogs=[10, 11],
            ocr_tokens=[token("Modify", 230, 350, 30, 10)],
        )
        driver._trade_row = (0.2, 0.5)
        driver._menu_offsets["modify"] = (30.0, -50.0)
        dialog = driver._open_position_dialog(42, "modify")
        self.assertEqual(dialog, 11)
        self.assertEqual(driver.dismissed, 1)
        self.assertEqual(driver.locate_calls, [True, False])


class ValidationAndDeadlineTests(unittest.TestCase):
    class FakeDriver(gui_agent.GuiDriver):
        def __init__(self) -> None:
            super().__init__()
            self.opened: list[tuple[int, str]] = []
            self.focused: list[int] = []
            self.dismissed = 0

        def _open_position_dialog(self, ticket: int, menu_word: str) -> int:
            self.opened.append((ticket, menu_word))
            return 42

        def _dismiss_safely(self) -> None:
            self.dismissed += 1

    def test_invalid_fields_are_rejected_before_opening_dialog(self) -> None:
        driver = self.FakeDriver()
        cases = [
            (
                "order",
                {
                    "symbol": "BTCUSDm",
                    "side": "hold",
                    "volume": "0.01",
                    "sl": "1",
                    "tp": "2",
                },
            ),
            (
                "order",
                {
                    "symbol": "BTCUSDm",
                    "side": "buy",
                    "volume": "0",
                    "sl": "1",
                    "tp": "2",
                },
            ),
            ("close", {"ticket": 42, "volume": "0"}),
            ("close", {"ticket": 0, "volume": "0.01"}),
            (
                "modify",
                {
                    "ticket": 42,
                    "sl": "-1",
                    "tp": "2",
                    "current_sl": 1,
                    "current_tp": 2,
                },
            ),
            (
                "modify",
                {
                    "ticket": 42,
                    "sl": "1",
                    "tp": "2",
                    "current_sl": "nan",
                    "current_tp": 2,
                },
            ),
        ]
        for method, body in cases:
            with (
                self.subTest(method=method, body=body),
                self.assertRaises((ValueError, gui_agent.GuiError)),
            ):
                getattr(driver, method)(body)
        self.assertEqual(driver.opened, [])

    def test_expired_deadline_blocks_submit_before_calling_win_gui(self) -> None:
        driver = self.FakeDriver()
        token = gui_agent._REQUEST_DEADLINE_MS.set(int(time.time() * 1000) - 1000)
        try:
            with (
                mock.patch.object(gui_agent, "win_gui_call") as win_call,
                self.assertRaises(gui_agent.GuiError) as ctx,
            ):
                driver.order(
                    {
                        "symbol": "BTCUSDm",
                        "side": "buy",
                        "volume": "0.01",
                        "sl": "89000.00",
                        "tp": "92000.00",
                    }
                )
            win_call.assert_not_called()
            self.assertEqual(ctx.exception.code, "deadline_expired")
            self.assertEqual(ctx.exception.status, 408)

            with (
                mock.patch.object(gui_agent, "win_gui_call") as win_call,
                self.assertRaises(gui_agent.GuiError) as ctx2,
            ):
                driver.modify(
                    {
                        "ticket": 42,
                        "sl": "90000.00",
                        "tp": "91000.00",
                        "current_sl": 89000.0,
                        "current_tp": 92000.0,
                    }
                )
            win_call.assert_not_called()
            self.assertEqual(ctx2.exception.code, "deadline_expired")
            self.assertEqual(driver.opened, [])
        finally:
            gui_agent._REQUEST_DEADLINE_MS.reset(token)

    def test_win_gui_error_status_classification(self) -> None:
        self.assertEqual(
            gui_agent._gui_error_status(gui_agent.GuiError("bad", status=422)),
            422,
        )
        self.assertEqual(
            gui_agent._gui_error_status(
                gui_agent.GuiError("late", code="deadline_expired")
            ),
            408,
        )
        self.assertEqual(
            gui_agent._gui_error_status(gui_agent.GuiError("rejected", rejected=True)),
            422,
        )
        self.assertEqual(
            gui_agent._gui_error_status(gui_agent.GuiError("unknown", submitted=True)),
            503,
        )
        self.assertEqual(
            gui_agent._gui_error_status(
                gui_agent.GuiError(
                    "late after submit", code="deadline_expired", submitted=True
                )
            ),
            503,
        )
        self.assertEqual(
            gui_agent._gui_error_status(gui_agent.GuiError("unavailable")),
            503,
        )


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._body = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self) -> bytes:
        return self._body


class WinGuiCallTests(unittest.TestCase):
    def test_http_error_payload_classified(self) -> None:
        def http_error(code: int, payload: dict) -> urllib.error.HTTPError:
            return urllib.error.HTTPError(
                "http://win-gui/order",
                code,
                "error",
                {},
                io.BytesIO(json.dumps(payload).encode()),
            )

        with (
            mock.patch.object(
                gui_agent.urllib.request,
                "urlopen",
                side_effect=http_error(
                    422,
                    {
                        "ok": False,
                        "error": "broker rejected",
                        "submitted": True,
                        "rejected": True,
                    },
                ),
            ),
            self.assertRaises(gui_agent.GuiError) as ctx,
        ):
            gui_agent.win_gui_call("/order", {"symbol": "BTCUSDm"})
        self.assertEqual(ctx.exception.status, 422)
        self.assertTrue(ctx.exception.rejected)
        self.assertTrue(ctx.exception.submitted)

        with (
            mock.patch.object(
                gui_agent.urllib.request,
                "urlopen",
                side_effect=http_error(
                    503,
                    {
                        "ok": False,
                        "error": "outcome unknown",
                        "submitted": True,
                        "ambiguous": True,
                    },
                ),
            ),
            self.assertRaises(gui_agent.GuiError) as ctx2,
        ):
            gui_agent.win_gui_call("/order", {"symbol": "BTCUSDm"})
        self.assertEqual(ctx2.exception.status, 503)
        self.assertTrue(ctx2.exception.ambiguous)
        self.assertEqual(gui_agent._gui_error_status(ctx2.exception), 503)

    def test_transport_timeout_on_mutation_is_ambiguous(self) -> None:
        with (
            mock.patch.object(
                gui_agent.urllib.request,
                "urlopen",
                side_effect=TimeoutError("timed out"),
            ),
            self.assertRaises(gui_agent.GuiError) as ctx,
        ):
            gui_agent.win_gui_call("/order", {"symbol": "BTCUSDm"})
        self.assertEqual(ctx.exception.status, 503)
        self.assertTrue(ctx.exception.ambiguous)

        with (
            mock.patch.object(
                gui_agent.urllib.request,
                "urlopen",
                side_effect=TimeoutError("timed out"),
            ),
            self.assertRaises(gui_agent.GuiError) as ctx2,
        ):
            gui_agent.win_gui_call("/healthz")
        self.assertEqual(ctx2.exception.status, 503)
        self.assertFalse(ctx2.exception.ambiguous)

    def test_deadline_and_operation_headers_forwarded(self) -> None:
        captured = {}
        request_deadline = int(time.time() * 1000.0) + 5000

        def fake_urlopen(req, timeout):
            captured["headers"] = {
                key.lower(): value for key, value in req.headers.items()
            }
            captured["timeout"] = timeout
            return _FakeResponse({"ok": True})

        deadline_token = gui_agent._REQUEST_DEADLINE_MS.set(request_deadline)
        operation_token = gui_agent._REQUEST_OPERATION_ID.set("op-9")
        try:
            with mock.patch.object(
                gui_agent.urllib.request,
                "urlopen",
                side_effect=fake_urlopen,
            ):
                gui_agent.win_gui_call("/order", {"symbol": "BTCUSDm"})
        finally:
            gui_agent._REQUEST_DEADLINE_MS.reset(deadline_token)
            gui_agent._REQUEST_OPERATION_ID.reset(operation_token)
        forwarded = int(captured["headers"]["x-deadline-ms"])
        self.assertGreater(forwarded, int(time.time() * 1000.0))
        self.assertLessEqual(forwarded, request_deadline)
        self.assertEqual(captured["headers"]["x-operation-id"], "op-9")
        self.assertGreater(captured["timeout"], 0.0)
        self.assertLessEqual(captured["timeout"], gui_agent.WIN_GUI_TIMEOUT)

    def test_win_gui_deadline_is_capped_below_agent_http_timeout(self) -> None:
        captured = {}

        def fake_urlopen(req, timeout):
            captured["headers"] = {
                key.lower(): value for key, value in req.headers.items()
            }
            captured["timeout"] = timeout
            return _FakeResponse({"ok": True})

        with mock.patch.object(
            gui_agent.urllib.request, "urlopen", side_effect=fake_urlopen
        ):
            gui_agent.win_gui_call("/order", {"symbol": "BTCUSDm"})
        forwarded = int(captured["headers"]["x-deadline-ms"]) / 1000.0
        self.assertLessEqual(forwarded, time.time() + gui_agent.WIN_GUI_TIMEOUT)
        self.assertLessEqual(captured["timeout"], gui_agent.WIN_GUI_TIMEOUT)

    def test_dismiss_safely_logs_failure_instead_of_silent_pass(self) -> None:
        buf = io.StringIO()
        with (
            mock.patch.object(
                gui_agent,
                "win_gui_call",
                side_effect=gui_agent.GuiError("dismiss borked"),
            ),
            contextlib.redirect_stderr(buf),
        ):
            gui_agent.GuiDriver._dismiss_safely()
        output = buf.getvalue()
        self.assertIn("dismiss_failed", output)
        self.assertIn("dismiss borked", output)

    def test_health_check_propagates_win_gui_failure(self) -> None:
        with (
            mock.patch.object(gui_agent.DRIVER, "_xdo", return_value=""),
            mock.patch.object(
                gui_agent,
                "win_gui_call",
                side_effect=gui_agent.GuiError("main not foreground", status=503),
            ),
            self.assertRaises(gui_agent.GuiError),
        ):
            gui_agent.health_check()

        with (
            mock.patch.object(gui_agent.DRIVER, "_xdo", return_value=""),
            mock.patch.object(gui_agent, "win_gui_call", return_value={"ok": True}),
        ):
            out = gui_agent.health_check()
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["service"], "mt5-gui-agent")


class DryRunTests(unittest.TestCase):
    def test_dry_run_reports_x11_and_win_gui_ready_without_orders(self) -> None:
        with (
            mock.patch.dict(gui_agent.os.environ, {"DISPLAY": ":99"}),
            mock.patch.object(
                gui_agent.shutil, "which", return_value="/usr/bin/xdotool"
            ),
            mock.patch.object(gui_agent.DRIVER, "_xdo", return_value="1920 1080"),
            mock.patch.object(
                gui_agent,
                "win_gui_call",
                return_value={"ok": True, "main": 101, "foreground": 101},
            ) as win_gui,
            mock.patch.object(
                gui_agent.DRIVER,
                "order",
                side_effect=AssertionError("dry-run must never place orders"),
            ),
        ):
            out = gui_agent.dry_run()
        self.assertTrue(out["ok"])
        self.assertEqual(out["mode"], "HERETIC")
        self.assertEqual(out["error"], "")
        by_name = {check["name"]: check for check in out["checks"]}
        self.assertTrue(by_name["x11_automation"]["ok"])
        self.assertEqual(by_name["x11_automation"]["status"], "pass")
        self.assertTrue(by_name["win_gui_ready"]["ok"])
        self.assertEqual(by_name["win_gui_ready"]["status"], "pass")
        win_gui.assert_called_once()
        self.assertEqual(win_gui.call_args.args[0], "/healthz")

    def test_dry_run_fails_on_missing_display_xdotool_and_blocking_dialog(self) -> None:
        with (
            mock.patch.dict(gui_agent.os.environ, {"DISPLAY": ""}),
            mock.patch.object(gui_agent.shutil, "which", return_value=None),
            mock.patch.object(
                gui_agent,
                "win_gui_call",
                side_effect=gui_agent.GuiError(
                    "win-gui /healthz: HTTP 503: blocking dialog(s): Alert",
                    status=503,
                    code="blocking_dialog",
                    details={"dialogs": [{"title": "Alert"}]},
                ),
            ),
        ):
            out = gui_agent.dry_run()
        self.assertFalse(out["ok"])
        self.assertEqual(out["mode"], "HERETIC")
        by_name = {check["name"]: check for check in out["checks"]}
        self.assertFalse(by_name["x11_automation"]["ok"])
        self.assertIn("DISPLAY", by_name["x11_automation"]["detail"])
        self.assertFalse(by_name["win_gui_ready"]["ok"])
        self.assertIn("blocking dialog", by_name["win_gui_ready"]["detail"])
        self.assertIn("DISPLAY is not set", out["error"])
        self.assertIn("blocking dialog", out["error"])

    def test_dry_run_fails_when_xdotool_missing_or_display_unreachable(self) -> None:
        with (
            mock.patch.dict(gui_agent.os.environ, {"DISPLAY": ":99"}),
            mock.patch.object(gui_agent.shutil, "which", return_value=None),
            mock.patch.object(gui_agent, "win_gui_call", return_value={"ok": True}),
        ):
            out = gui_agent.dry_run()
        self.assertFalse(out["ok"])
        x11 = next(c for c in out["checks"] if c["name"] == "x11_automation")
        self.assertIn("xdotool not found", x11["detail"])

        with (
            mock.patch.dict(gui_agent.os.environ, {"DISPLAY": ":99"}),
            mock.patch.object(
                gui_agent.shutil, "which", return_value="/usr/bin/xdotool"
            ),
            mock.patch.object(
                gui_agent.DRIVER,
                "_xdo",
                side_effect=gui_agent.GuiError("xdotool getdisplaygeometry failed"),
            ),
            mock.patch.object(gui_agent, "win_gui_call", return_value={"ok": True}),
        ):
            out = gui_agent.dry_run()
        self.assertFalse(out["ok"])
        x11 = next(c for c in out["checks"] if c["name"] == "x11_automation")
        self.assertFalse(x11["ok"])
        self.assertIn("getdisplaygeometry", x11["detail"])

    def test_dry_run_route_serves_structured_json(self) -> None:
        server = gui_agent.ThreadingHTTPServer(("127.0.0.1", 0), gui_agent.Handler)
        port = server.server_address[1]
        thread = gui_agent.threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        payload = {
            "ok": False,
            "mode": "HERETIC",
            "checks": [
                {
                    "name": "win_gui_ready",
                    "ok": False,
                    "status": "fail",
                    "detail": "blocking dialog",
                }
            ],
            "error": "win_gui_ready: blocking dialog",
        }
        try:
            with (
                mock.patch.object(gui_agent, "dry_run", return_value=payload),
                gui_agent.urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/dry-run", timeout=5
                ) as resp,
            ):
                status = resp.status
                body = json.loads(resp.read())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertEqual(status, 200)
        self.assertEqual(body, payload)
