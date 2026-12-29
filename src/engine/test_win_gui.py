"""Unit tests for the MT5 Win32 helper readback, dialogs, focus and readiness."""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import win_gui
from win_gui import WinGuiError


class ReadbackMatchTests(unittest.TestCase):
    def test_match_number_accepts_exact_and_separator_variants(self) -> None:
        self.assertTrue(win_gui.match_number("44100.00", "44100.00"))
        self.assertTrue(win_gui.match_number("44100,00", "44100.00"))
        self.assertTrue(win_gui.match_number("44,100.00", "44100.00"))
        self.assertTrue(win_gui.match_number("0.01", "0.01"))

    def test_match_number_rejects_decimal_shift_and_wrong_scale(self) -> None:
        self.assertFalse(win_gui.match_number("4410000", "44100.00"))
        self.assertFalse(win_gui.match_number("4410.00", "44100.00"))
        self.assertFalse(win_gui.match_number("44100,001", "44100.00"))
        self.assertFalse(win_gui.match_number("-44100.00", "44100.00"))
        self.assertFalse(win_gui.match_number("-0.01", "0.01"))
        self.assertFalse(win_gui.match_number("", "0.01"))
        self.assertFalse(win_gui.match_number("0.01", ""))
        self.assertFalse(win_gui.match_number("abc", "0.01"))

    def test_match_number_digits_tolerance_is_half_tick(self) -> None:
        self.assertTrue(win_gui.match_number("44100.004", "44100.00", digits=2))
        self.assertFalse(win_gui.match_number("44100.01", "44100.00", digits=2))
        self.assertTrue(win_gui.match_number("0.010000", "0.01", tolerance="0.000001"))
        self.assertFalse(win_gui.match_number("0.02", "0.01", tolerance="0.000001"))

    def test_match_number_rejects_sign_negative_zero_and_bad_tolerance(self) -> None:
        self.assertFalse(win_gui.match_number("-0", "0"))
        self.assertFalse(win_gui.match_number("+0.01", "-0.01"))
        self.assertFalse(win_gui.match_number("0.01", "0.01", tolerance="-1"))


class FakeWindow:
    def __init__(
        self,
        hwnd: int,
        cls: str,
        title: str = "",
        *,
        visible: bool = True,
        enabled: bool = True,
        rect: tuple[int, int, int, int] = (0, 0, 200, 80),
        parent: int | None = None,
    ) -> None:
        self.hwnd = hwnd
        self.cls = cls
        self.title = title
        self.visible = visible
        self.enabled = enabled
        self.rect = rect
        self.parent = parent


class FakeUser32:
    def __init__(self, windows: dict[int, FakeWindow]) -> None:
        self.windows = windows
        self.foreground = 0
        self.deny_foreground = False
        self.clicks: list[int] = []
        self.posts: list[tuple[int, int]] = []
        self.keys: list[tuple[int, int]] = []
        self.show_calls: list[tuple[int, int]] = []
        self.set_fg_calls: list[int] = []
        self.bring_calls: list[int] = []
        self.on_click: dict[int, object] = {}
        self.on_post: dict[int, object] = {}
        self.on_key = None

    def IsWindowVisible(self, hwnd: int) -> bool:
        window = self.windows.get(hwnd)
        return bool(window and window.visible)

    def IsWindowEnabled(self, hwnd: int) -> bool:
        window = self.windows.get(hwnd)
        return bool(window and window.enabled)

    def GetForegroundWindow(self) -> int:
        return self.foreground

    def ShowWindow(self, hwnd: int, command: int) -> int:
        self.show_calls.append((hwnd, command))
        window = self.windows.get(hwnd)
        if window is not None:
            window.visible = True
        return 1

    def SetForegroundWindow(self, hwnd: int) -> int:
        self.set_fg_calls.append(hwnd)
        window = self.windows.get(hwnd)
        if self.deny_foreground or window is None or not window.enabled:
            return 0
        self.foreground = hwnd
        return 1

    def BringWindowToTop(self, hwnd: int) -> int:
        self.bring_calls.append(hwnd)
        return 1

    def IsIconic(self, _hwnd: int) -> bool:
        return False

    def SendMessageW(self, hwnd: int, msg: int, _wparam: int = 0, _lparam: int = 0):
        if msg == win_gui.BM_CLICK:
            self.clicks.append(hwnd)
            callback = self.on_click.get(hwnd)
            if callback is not None:
                callback()
        return 1

    def PostMessageW(self, hwnd: int, msg: int, _wparam: int = 0, _lparam: int = 0):
        self.posts.append((hwnd, msg))
        callback = self.on_post.get(hwnd)
        if callback is not None:
            callback()
        return 1

    def keybd_event(self, vk: int, _scan: int, flags: int, _extra: int) -> None:
        self.keys.append((vk, flags))
        if self.on_key is not None:
            self.on_key(vk, flags)

    def GetDlgCtrlID(self, _hwnd: int) -> int:
        return 0


class FakeGui:
    MAIN_CLS = "MetaQuotes::MetaTrader::5.00"

    def __init__(self) -> None:
        self.windows: dict[int, FakeWindow] = {}
        self.user32 = FakeUser32(self.windows)
        self._next = 100
        self.main = self.add_window(
            self.MAIN_CLS, "MetaTrader 5", rect=(0, 0, 1000, 700)
        )
        self.user32.foreground = self.main

    def add_window(
        self,
        cls: str,
        title: str = "",
        *,
        visible: bool = True,
        enabled: bool = True,
        rect: tuple[int, int, int, int] = (100, 100, 300, 180),
        parent: int | None = None,
    ) -> int:
        self._next += 1
        hwnd = self._next
        self.windows[hwnd] = FakeWindow(
            hwnd,
            cls,
            title,
            visible=visible,
            enabled=enabled,
            rect=rect,
            parent=parent,
        )
        return hwnd

    def add_dialog(self, title: str) -> int:
        return self.add_window("#32770", title)

    def add_button(
        self,
        parent: int,
        text: str,
        *,
        on_click=None,
        rect: tuple[int, int, int, int] = (110, 130, 170, 155),
    ) -> int:
        hwnd = self.add_window("Button", text, parent=parent, rect=rect)
        if on_click is not None:
            self.user32.on_click[hwnd] = on_click
        return hwnd

    def add_static(
        self,
        parent: int,
        text: str,
        *,
        rect: tuple[int, int, int, int] = (110, 105, 280, 120),
    ) -> int:
        return self.add_window("Static", text, parent=parent, rect=rect)

    def close_window(self, hwnd: int) -> None:
        self.windows.pop(hwnd, None)

    def patch(self):
        return mock.patch.multiple(
            win_gui,
            USER32=self.user32,
            all_windows=lambda: [
                hwnd for hwnd, window in self.windows.items() if window.parent is None
            ],
            child_windows=lambda parent: [
                hwnd for hwnd, window in self.windows.items() if window.parent == parent
            ],
            class_name=lambda hwnd: (
                self.windows[hwnd].cls if hwnd in self.windows else ""
            ),
            get_text=lambda hwnd: (
                self.windows[hwnd].title if hwnd in self.windows else ""
            ),
            window_rect=lambda hwnd: (
                self.windows[hwnd].rect if hwnd in self.windows else (0, 0, 0, 0)
            ),
        )


class DialogVisibilityTests(unittest.TestCase):
    def test_visible_dialogs_includes_and_classifies_all_32770_windows(self) -> None:
        gui = FakeGui()
        login = gui.add_dialog("Login")
        connection = gui.add_dialog("Connection lost")
        alert = gui.add_dialog("Alert")
        gui.add_static(alert, "Not enough money")
        order = gui.add_dialog("Order: BTCUSDm")
        position = gui.add_dialog("Position: #42 buy 0.01 BTCUSDm")
        other = gui.add_dialog("Some prompt")
        gui.add_window("Notepad", "Unrelated")
        gui.add_window("#32770", "Hidden", visible=False)
        with gui.patch():
            dialogs = win_gui.visible_dialogs()
            infos = win_gui.dialog_infos(dialogs)
        self.assertEqual(
            set(dialogs),
            {login, connection, alert, order, position, other},
        )
        by_title = {info["title"]: info for info in infos}
        self.assertEqual(by_title["Login"]["category"], "login")
        self.assertEqual(by_title["Connection lost"]["category"], "connection")
        self.assertEqual(by_title["Alert"]["category"], "error")
        self.assertIn("Not enough money", by_title["Alert"]["text"])
        self.assertEqual(by_title["Order: BTCUSDm"]["category"], "order")
        self.assertEqual(
            by_title["Position: #42 buy 0.01 BTCUSDm"]["category"], "position"
        )
        self.assertEqual(by_title["Some prompt"]["category"], "ambiguous")
        self.assertEqual(win_gui.classify_dialog("Error", "boom"), "ambiguous")
        self.assertEqual(
            win_gui.classify_dialog("Alert", "Trade timeout"), "connection"
        )
        self.assertEqual(win_gui.classify_dialog("Error", "invalid stops"), "error")
        self.assertEqual(
            win_gui.classify_dialog("Confirm", "Are you sure?"), "confirmation"
        )
        self.assertEqual(
            win_gui.classify_dialog(
                "Welcome to LiveUpdate",
                'Updates have been downloaded. Press "Restart" to restart.',
            ),
            "liveupdate",
        )

    def test_liveupdate_dismisses_without_clicking_restart(self) -> None:
        gui = FakeGui()
        popup = gui.add_dialog("Welcome to LiveUpdate")
        gui.add_static(popup, 'Updates have been downloaded. Press "Restart".')
        restart = gui.add_button(popup, "Restart")
        cancel = gui.add_button(popup, "Cancel")
        gui.user32.on_click[cancel] = lambda: setattr(
            gui.windows[popup], "visible", False
        )
        with gui.patch():
            ready = win_gui.check_ready()
        self.assertEqual(ready["main"], gui.main)
        self.assertNotIn(restart, gui.user32.clicks)
        self.assertIn(cancel, gui.user32.clicks)

    def test_liveupdate_alone_clicks_later_and_check_ready_succeeds(self) -> None:
        gui = FakeGui()
        popup = gui.add_dialog("Welcome to LiveUpdate")
        gui.add_static(popup, 'Updates have been downloaded. Press "Restart".')
        restart = gui.add_button(popup, "Restart")
        later = gui.add_button(popup, "Later", on_click=lambda: gui.close_window(popup))
        with gui.patch():
            ready = win_gui.check_ready()
            remaining = win_gui.visible_dialogs()
        self.assertEqual(ready["main"], gui.main)
        self.assertIn(later, gui.user32.clicks)
        self.assertNotIn(restart, gui.user32.clicks)
        self.assertEqual(remaining, [])

    def test_liveupdate_dismissed_alongside_blocking_dialog(self) -> None:
        gui = FakeGui()
        popup = gui.add_dialog("Welcome to LiveUpdate")
        gui.add_static(popup, 'Updates have been downloaded. Press "Restart".')
        restart = gui.add_button(popup, "Restart")
        later = gui.add_button(popup, "Later", on_click=lambda: gui.close_window(popup))
        wizard = gui.add_dialog("")
        wizard_cancel = gui.add_button(wizard, "Cancel")
        with gui.patch(), self.assertRaises(WinGuiError) as ctx:
            win_gui.check_ready()
        self.assertEqual(ctx.exception.code, "blocking_dialog")
        self.assertEqual([d["hwnd"] for d in ctx.exception.dialogs], [wizard])
        self.assertEqual(ctx.exception.dialogs[0]["category"], "ambiguous")
        self.assertIn(later, gui.user32.clicks)
        self.assertNotIn(restart, gui.user32.clicks)
        self.assertNotIn(wizard_cancel, gui.user32.clicks)
        self.assertIn(wizard, gui.windows)

    def test_dismiss_dialogs_fails_loudly_when_dialog_cannot_close(self) -> None:
        gui = FakeGui()
        alert = gui.add_dialog("Alert")
        gui.add_static(alert, "Not enough money")
        gui.add_button(alert, "OK")
        with gui.patch(), self.assertRaises(WinGuiError) as ctx:
            win_gui.dismiss_dialogs(timeout=0.05)
        exc = ctx.exception
        self.assertEqual(exc.code, "dialog_dismiss_failed")
        self.assertIn("could not dismiss", str(exc))
        self.assertIn("Alert", str(exc))
        self.assertIn("Not enough money", str(exc))
        self.assertEqual(exc.dialogs[0]["category"], "error")
        self.assertTrue(exc.diagnostics)

    def test_dismiss_dialogs_clicks_ok_and_confirmation_cancel(self) -> None:
        gui = FakeGui()
        alert = gui.add_dialog("Alert")
        alert_ok = gui.add_button(alert, "OK", on_click=lambda: gui.close_window(alert))
        with gui.patch():
            win_gui.dismiss_dialogs(timeout=0.2)
            self.assertEqual(win_gui.visible_dialogs(), [])
        self.assertIn(alert_ok, gui.user32.clicks)

        gui2 = FakeGui()
        confirm = gui2.add_dialog("Confirmation")
        confirm_ok = gui2.add_button(confirm, "OK")
        confirm_cancel = gui2.add_button(
            confirm, "Cancel", on_click=lambda: gui2.close_window(confirm)
        )
        with gui2.patch():
            win_gui.dismiss_dialogs(timeout=0.2)
        self.assertIn(confirm_cancel, gui2.user32.clicks)
        self.assertNotIn(confirm_ok, gui2.user32.clicks)


class FocusAndOrderDialogTests(unittest.TestCase):
    def test_focus_main_rejects_disabled_and_reports_foreground_failure(self) -> None:
        gui = FakeGui()
        gui.windows[gui.main].enabled = False
        with gui.patch(), self.assertRaises(WinGuiError) as ctx:
            win_gui.focus_main()
        self.assertEqual(ctx.exception.code, "main_disabled")
        self.assertIn("disabled", str(ctx.exception))
        self.assertFalse(ctx.exception.diagnostics["main"]["enabled"])

        gui2 = FakeGui()
        other = gui2.add_window("OtherApp", "Other")
        gui2.user32.foreground = other
        gui2.user32.deny_foreground = True
        with (
            gui2.patch(),
            mock.patch.object(win_gui, "FOCUS_TIMEOUT", 0.05),
            self.assertRaises(WinGuiError) as ctx2,
        ):
            win_gui.focus_main()
        self.assertEqual(ctx2.exception.code, "focus_failed")
        self.assertIn("could not be foreground", str(ctx2.exception))
        self.assertIn("foreground", str(ctx2.exception))
        self.assertTrue(gui2.user32.set_fg_calls)

        gui3 = FakeGui()
        gui3.close_window(gui3.main)
        with gui3.patch(), self.assertRaises(WinGuiError) as ctx3:
            win_gui.focus_main()
        self.assertEqual(ctx3.exception.code, "main_not_found")

    def test_open_order_dialog_dismisses_stale_login_and_verifies_foreground(
        self,
    ) -> None:
        gui = FakeGui()
        login = gui.add_dialog("Login")
        gui.add_button(login, "Cancel", on_click=lambda: gui.close_window(login))
        opened = {}

        def on_key(vk: int, flags: int) -> None:
            if vk == win_gui.VK_F9 and flags == 2 and "order" not in opened:
                hwnd = gui.add_dialog("Order: BTCUSDm")
                gui.add_static(hwnd, "Volume:")
                opened["order"] = hwnd

        gui.user32.on_key = on_key
        with gui.patch():
            dialog = win_gui.open_order_dialog()
        self.assertEqual(dialog, opened["order"])
        self.assertNotIn(login, gui.windows)
        self.assertEqual(gui.user32.foreground, gui.main)
        self.assertIn((win_gui.VK_F9, 0), gui.user32.keys)
        self.assertIn((win_gui.VK_F9, 2), gui.user32.keys)

    def test_open_order_dialog_fails_when_login_cannot_be_dismissed(self) -> None:
        gui = FakeGui()
        login = gui.add_dialog("Login")
        gui.add_static(login, "Authorization required")
        gui.add_button(login, "OK")
        with (
            gui.patch(),
            mock.patch.object(win_gui, "DIALOG_CLOSE_TIMEOUT", 0.05),
            self.assertRaises(WinGuiError) as ctx,
        ):
            win_gui.open_order_dialog()
        self.assertEqual(ctx.exception.code, "blocked_by_dialog")
        self.assertIn("Login", str(ctx.exception))
        self.assertIn("Authorization required", str(ctx.exception))
        self.assertEqual(gui.user32.keys, [])

    def test_order_with_expired_deadline_never_opens_dialog(self) -> None:
        gui = FakeGui()
        payload = {
            "symbol": "BTCUSDm",
            "side": "buy",
            "volume": "0.01",
            "sl": "89000.00",
            "tp": "92000.00",
        }
        with (
            gui.patch(),
            mock.patch.object(win_gui, "open_order_dialog") as open_dialog,
            self.assertRaises(WinGuiError) as ctx,
        ):
            win_gui.order(payload, deadline_ms=int(time.time() * 1000) - 1000)
        self.assertEqual(ctx.exception.code, "deadline_expired")
        self.assertFalse(ctx.exception.submitted)
        open_dialog.assert_not_called()
        self.assertEqual(gui.user32.keys, [])


class HealthReadinessTests(unittest.TestCase):
    def test_check_ready_requires_no_dialogs_foreground_and_enabled(self) -> None:
        gui = FakeGui()
        with gui.patch():
            ready = win_gui.check_ready()
        self.assertEqual(ready["main"], gui.main)
        self.assertEqual(ready["foreground"], gui.main)

        alert = gui.add_dialog("Alert")
        gui.add_static(alert, "Not enough money")
        gui.add_button(alert, "OK")
        with gui.patch(), self.assertRaises(WinGuiError) as ctx:
            win_gui.check_ready()
        self.assertEqual(ctx.exception.code, "blocking_dialog")
        self.assertIn("Alert", str(ctx.exception))
        self.assertIn("Not enough money", str(ctx.exception))

        gui.close_window(alert)
        other = gui.add_window("OtherApp", "Other")
        gui.user32.foreground = other
        with gui.patch(), self.assertRaises(WinGuiError) as ctx2:
            win_gui.check_ready()
        self.assertEqual(ctx2.exception.code, "main_not_foreground")

        gui.user32.foreground = gui.main
        gui.windows[gui.main].enabled = False
        with gui.patch(), self.assertRaises(WinGuiError) as ctx3:
            win_gui.check_ready()
        self.assertEqual(ctx3.exception.code, "main_disabled")

    def test_error_status_mapping_for_http_contract(self) -> None:
        self.assertEqual(
            win_gui._error_status(WinGuiError("bad", code="validation_error")),
            400,
        )
        self.assertEqual(
            win_gui._error_status(WinGuiError("late", code="deadline_expired")),
            408,
        )
        self.assertEqual(
            win_gui._error_status(
                WinGuiError(
                    "rejected",
                    code="broker_rejected",
                    submitted=True,
                    rejected=True,
                )
            ),
            422,
        )
        self.assertEqual(
            win_gui._error_status(
                WinGuiError("unknown", submitted=True, ambiguous=True)
            ),
            503,
        )
        self.assertEqual(
            win_gui._error_status(
                WinGuiError(
                    "deadline after submit", code="deadline_expired", submitted=True
                )
            ),
            503,
        )
        self.assertEqual(
            win_gui._error_status(WinGuiError("focus", code="focus_failed")),
            503,
        )


if __name__ == "__main__":
    unittest.main()
