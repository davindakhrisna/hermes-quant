"""Win32 control driver for the MetaTrader 5 desktop window.

Runs inside Wine with the Windows Python bundled in the mt5 image. It is only
used by the Linux GUI agent when TRADING_MODE=HERETIC. Every value is set with
real edit-control input messages and read back from the controls before any
submit button is clicked.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    USER32 = ctypes.windll.user32
except AttributeError:
    USER32 = None

if USER32 is not None:
    USER32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    USER32.SendMessageW.restype = wt.LPARAM
    USER32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    USER32.PostMessageW.restype = wt.BOOL
    USER32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    USER32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    USER32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    USER32.IsWindowVisible.argtypes = [wt.HWND]
    USER32.IsWindowVisible.restype = wt.BOOL
    USER32.GetParent.argtypes = [wt.HWND]
    USER32.GetParent.restype = wt.HWND
    USER32.GetDlgCtrlID.argtypes = [wt.HWND]
    USER32.GetDlgCtrlID.restype = ctypes.c_int
    USER32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    USER32.SetForegroundWindow.argtypes = [wt.HWND]
    USER32.keybd_event.argtypes = [wt.BYTE, wt.BYTE, wt.DWORD, ctypes.c_size_t]

if USER32 is not None:
    ENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    USER32.EnumWindows.argtypes = [ENUMPROC, wt.LPARAM]
    USER32.EnumChildWindows.argtypes = [wt.HWND, ENUMPROC, wt.LPARAM]
else:
    ENUMPROC = None

WM_SETTEXT = 0x000C
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
BM_CLICK = 0x00F5
WM_CHAR = 0x0102
EM_SETSEL = 0x00B1
WM_CLEAR = 0x0303
CBN_EDITCHANGE = 5
CBN_SELCHANGE = 1
VK_F9 = 0x78
HOST = os.environ.get("MT5_WIN_GUI_HOST", "127.0.0.1")
PORT = int(os.environ.get("MT5_WIN_GUI_PORT", "8092"))


class WinGuiError(RuntimeError):
    pass


class Control:
    def __init__(self, hwnd, cls, text, rect):
        self.hwnd = hwnd
        self.cls = cls
        self.text = text
        self.rect = rect

    @property
    def cy(self):
        return (self.rect[1] + self.rect[3]) / 2.0

    @property
    def cx(self):
        return (self.rect[0] + self.rect[2]) / 2.0


def send(hwnd, msg, wparam=0, lparam=0):
    return USER32.SendMessageW(hwnd, msg, wparam, lparam)


def get_text(hwnd):
    length = send(hwnd, WM_GETTEXTLENGTH)
    size = max(4, int(length) + 2)
    buf = ctypes.create_unicode_buffer(size)
    send(hwnd, WM_GETTEXT, size, ctypes.addressof(buf))
    return buf.value


def class_name(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    USER32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_rect(hwnd):
    rect = wt.RECT()
    USER32.GetWindowRect(hwnd, ctypes.byref(rect))
    return (rect.left, rect.top, rect.right, rect.bottom)


def all_windows():
    windows = []
    callback = ENUMPROC(lambda hwnd, _lparam: (windows.append(hwnd), True)[1])
    USER32.EnumWindows(callback, 0)
    return windows


def child_windows(hwnd):
    children = []
    callback = ENUMPROC(lambda child, _lparam: (children.append(child), True)[1])
    USER32.EnumChildWindows(hwnd, callback, 0)
    return children


def visible_dialogs():
    out = []
    for hwnd in all_windows():
        if not USER32.IsWindowVisible(hwnd) or class_name(hwnd) != "#32770":
            continue
        title = get_text(hwnd)
        if title.startswith(("Order", "Position:")):
            out.append(hwnd)
    return out


def main_window():
    candidates = [
        hwnd
        for hwnd in all_windows()
        if USER32.IsWindowVisible(hwnd)
        and class_name(hwnd) == "MetaQuotes::MetaTrader::5.00"
    ]
    if not candidates:
        raise WinGuiError("MetaTrader main window not found")
    return max(
        candidates,
        key=lambda hwnd: (
            (window_rect(hwnd)[2] - window_rect(hwnd)[0])
            * (window_rect(hwnd)[3] - window_rect(hwnd)[1])
        ),
    )


def controls(dialog):
    labels = {}
    edits = []
    combos = []
    buttons = []
    statics = []
    for hwnd in child_windows(dialog):
        if not USER32.IsWindowVisible(hwnd):
            continue
        cls = class_name(hwnd)
        text = get_text(hwnd)
        ctrl = Control(hwnd, cls, text, window_rect(hwnd))
        if cls == "Static":
            labels[text.strip()] = ctrl
            statics.append(ctrl)
        elif cls == "Edit":
            edits.append(ctrl)
        elif cls == "ComboBox":
            combos.append(ctrl)
        elif cls == "Button":
            buttons.append(ctrl)
    return labels, edits, combos, buttons, statics


def dismiss_dialogs():
    deadline = time.time() + 2.5
    while time.time() < deadline:
        dialogs = visible_dialogs()
        if not dialogs:
            return
        for dialog in dialogs:
            clicked = False
            for button in controls(dialog)[3]:
                if button.text.strip() == "OK":
                    send(button.hwnd, BM_CLICK)
                    clicked = True
                    break
            if not clicked:
                USER32.PostMessageW(dialog, WM_CLOSE, 0, 0)
        time.sleep(0.03)
    raise WinGuiError("could not dismiss terminal dialog")


def find_dialog(prefix, ticket=None):
    for dialog in visible_dialogs():
        title = get_text(dialog)
        if not title.startswith(prefix):
            continue
        if ticket is not None and f"#{ticket}" not in title:
            continue
        return dialog
    raise WinGuiError(f"dialog {prefix!r} not found")


def edit_for_label(labels, edits, label):
    if label not in labels:
        raise WinGuiError(f"label {label!r} not found")
    reference = labels[label]
    candidates = [
        ctrl
        for ctrl in edits
        if ctrl.rect[0] >= reference.rect[2] - 6 and abs(ctrl.cy - reference.cy) <= 15
    ]
    if not candidates:
        raise WinGuiError(f"edit control for {label!r} not found")
    return min(
        candidates,
        key=lambda ctrl: (
            abs(ctrl.rect[0] - reference.rect[2]) + abs(ctrl.cy - reference.cy)
        ),
    )


def digits_only(text):
    return re.sub(r"[^0-9]", "", text)


def match_number(actual_text, expected_text):
    expected = digits_only(expected_text)
    return bool(expected) and digits_only(actual_text) == expected


def set_raw_text(hwnd, value):
    buf = ctypes.create_unicode_buffer(value)
    send(hwnd, WM_SETTEXT, 0, ctypes.addressof(buf))


def set_field_value(hwnd, value):
    send(hwnd, EM_SETSEL, 0, -1)
    if value:
        for char in value:
            send(hwnd, WM_CHAR, ord(char), 0)
    else:
        send(hwnd, WM_CLEAR, 0, 0)


def find_button(buttons, predicate):
    for button in buttons:
        if predicate(button.text.strip()):
            return button
    return None


def focus_main():
    main = main_window()
    USER32.ShowWindow(main, 5)
    USER32.SetForegroundWindow(main)
    time.sleep(0.03)
    return main


def open_order_dialog():
    dismiss_dialogs()
    focus_main()
    USER32.keybd_event(VK_F9, 0, 0, 0)
    USER32.keybd_event(VK_F9, 0, 2, 0)
    deadline = time.time() + 2.0
    while time.time() < deadline:
        for dialog in visible_dialogs():
            if get_text(dialog).startswith("Order"):
                return dialog
        time.sleep(0.01)
    raise WinGuiError("order dialog did not open")


def set_symbol(dialog, symbol):
    labels, edits, combos, _buttons, _statics = controls(dialog)
    if not combos:
        raise WinGuiError("symbol combo not found")
    combo = min(combos, key=lambda ctrl: ctrl.rect[1])
    cr = combo.rect
    inside = [
        ctrl
        for ctrl in edits
        if ctrl.rect[0] >= cr[0] - 6
        and ctrl.rect[2] <= cr[2] + 6
        and ctrl.rect[1] >= cr[1] - 6
        and ctrl.rect[3] <= cr[3] + 6
    ]
    if not inside:
        raise WinGuiError("symbol edit not found")
    edit = inside[0]
    set_raw_text(edit.hwnd, symbol)
    ctrl_id = USER32.GetDlgCtrlID(combo.hwnd)
    for code in (CBN_EDITCHANGE, CBN_SELCHANGE):
        send(
            dialog,
            WM_COMMAND,
            ((code & 0xFFFF) << 16) | (ctrl_id & 0xFFFF),
            combo.hwnd,
        )
    deadline = time.time() + 2.0
    while time.time() < deadline:
        title = get_text(dialog)
        labels, _edits, _combos, _buttons, _statics = controls(dialog)
        required = ("Volume:", "Stop Loss:", "Take Profit:", "Comment:")
        if symbol.casefold() in title.casefold() and all(
            name in labels for name in required
        ):
            return
        time.sleep(0.01)
    raise WinGuiError(f"symbol {symbol!r} did not load order form")


def select_market_execution(dialog):
    _labels, _edits, _combos, buttons, _statics = controls(dialog)
    button = find_button(buttons, lambda text: text == "Market Execution")
    if button is None:
        raise WinGuiError("Market Execution sidebar button not found")
    send(button.hwnd, BM_CLICK)
    deadline = time.time() + 0.8
    while time.time() < deadline:
        _labels, _edits, _combos, buttons, _statics = controls(dialog)
        if find_button(buttons, lambda text: text == "Buy by Market") and find_button(
            buttons, lambda text: text == "Sell by Market"
        ):
            return
        time.sleep(0.01)
    raise WinGuiError("market execution form did not become active")


def fill_and_verify_order(dialog, volume, sl, tp):
    labels, edits, _combos, _buttons, _statics = controls(dialog)
    for label, value in (
        ("Volume:", volume),
        ("Stop Loss:", sl),
        ("Take Profit:", tp),
        ("Comment:", ""),
    ):
        edit = edit_for_label(labels, edits, label)
        set_field_value(edit.hwnd, value)
        time.sleep(0.01)
    labels, edits, _combos, buttons, _statics = controls(dialog)
    for label, value in (
        ("Volume:", volume),
        ("Stop Loss:", sl),
        ("Take Profit:", tp),
    ):
        edit = edit_for_label(labels, edits, label)
        actual = get_text(edit.hwnd)
        if not match_number(actual, value):
            raise WinGuiError(f"{label} readback {actual!r} != {value!r}")
    comment = edit_for_label(labels, edits, "Comment:")
    if get_text(comment.hwnd).strip():
        raise WinGuiError("comment field is not empty")
    return buttons


def order(payload):
    started = time.perf_counter()
    symbol = str(payload["symbol"]).strip()
    side = str(payload["side"]).strip().lower()
    if side not in ("buy", "sell"):
        raise WinGuiError(f"invalid side {side!r}")
    if '"' in symbol or "\n" in symbol:
        raise WinGuiError("invalid symbol")
    volume = str(payload["volume"])
    sl = str(payload["sl"])
    tp = str(payload["tp"])
    dialog = open_order_dialog()
    try:
        set_symbol(dialog, symbol)
        select_market_execution(dialog)
        buttons = fill_and_verify_order(dialog, volume, sl, tp)
        name = "Buy by Market" if side == "buy" else "Sell by Market"
        button = find_button(buttons, lambda text: text == name)
        if button is None:
            raise WinGuiError(f"submit button {name!r} not found")
        send(button.hwnd, BM_CLICK)
        return {
            "ok": True,
            "latency_ms": round((time.perf_counter() - started) * 1000.0, 1),
        }
    except Exception:
        dismiss_dialogs()
        raise


def warmup(payload):
    started = time.perf_counter()
    symbol = str(payload.get("symbol", "")).strip()
    if not symbol:
        raise WinGuiError("warmup requires symbol")
    dialog = open_order_dialog()
    try:
        set_symbol(dialog, symbol)
        select_market_execution(dialog)
        return {
            "ok": True,
            "latency_ms": round((time.perf_counter() - started) * 1000.0, 1),
        }
    finally:
        dismiss_dialogs()


def modify_position(payload):
    started = time.perf_counter()
    ticket = int(payload["ticket"])
    sl = str(payload["sl"])
    tp = str(payload["tp"])
    current_sl = str(payload.get("current_sl_text", payload["current_sl"]))
    current_tp = str(payload.get("current_tp_text", payload["current_tp"]))
    dialog = find_dialog("Position:", ticket)
    labels, edits, _combos, buttons, _statics = controls(dialog)
    button = find_button(buttons, lambda text: text == "Modify Position")
    if button is None:
        raise WinGuiError("Modify Position button not found")
    send(button.hwnd, BM_CLICK)
    deadline = time.time() + 0.8
    while time.time() < deadline:
        labels, edits, _combos, buttons, _statics = controls(dialog)
        if "Stop Loss:" in labels and find_button(
            buttons, lambda text: text.startswith("Modify #")
        ):
            break
        time.sleep(0.01)
    labels, edits, _combos, buttons, _statics = controls(dialog)
    for label, expected in (
        ("Stop Loss:", current_sl),
        ("Take Profit:", current_tp),
    ):
        edit = edit_for_label(labels, edits, label)
        actual = get_text(edit.hwnd)
        if not match_number(actual, expected):
            raise WinGuiError(f"{label} current {actual!r} != {expected!r}")
    for label, value in (("Stop Loss:", sl), ("Take Profit:", tp)):
        edit = edit_for_label(labels, edits, label)
        set_field_value(edit.hwnd, value)
        time.sleep(0.01)
    labels, edits, _combos, buttons, _statics = controls(dialog)
    for label, value in (("Stop Loss:", sl), ("Take Profit:", tp)):
        edit = edit_for_label(labels, edits, label)
        actual = get_text(edit.hwnd)
        if not match_number(actual, value):
            raise WinGuiError(f"{label} readback {actual!r} != {value!r}")
    button = find_button(
        buttons,
        lambda text: text.startswith("Modify #") and f"#{ticket}" in text,
    )
    if button is None:
        raise WinGuiError("Modify submit button not found")
    send(button.hwnd, BM_CLICK)
    return {
        "ok": True,
        "latency_ms": round((time.perf_counter() - started) * 1000.0, 1),
    }


def close_position(payload):
    started = time.perf_counter()
    ticket = int(payload["ticket"])
    expected_volume = str(payload["volume"])
    dialog = find_dialog("Position:", ticket)
    labels, edits, _combos, buttons, _statics = controls(dialog)
    edit = edit_for_label(labels, edits, "Volume:")
    actual = get_text(edit.hwnd)
    if not match_number(actual, expected_volume):
        raise WinGuiError(f"close volume {actual!r} != {expected_volume!r}")
    button = find_button(
        buttons,
        lambda text: text.startswith("Close #") and f"#{ticket}" in text,
    )
    if button is None:
        raise WinGuiError("Close submit button not found")
    send(button.hwnd, BM_CLICK)
    return {
        "ok": True,
        "latency_ms": round((time.perf_counter() - started) * 1000.0, 1),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "hermes-quant-win-gui/0.1.0"

    def _json(self, status, payload):
        body = json.dumps(payload).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            return

    def do_GET(self):
        if self.path != "/healthz":
            self._json(404, {"ok": False, "error": "not found"})
            return
        try:
            main_window()
            self._json(200, {"ok": True, "service": "mt5-win-gui"})
        except WinGuiError as exc:
            self._json(503, {"ok": False, "error": str(exc)})

    def do_POST(self):
        routes = {
            "/order": order,
            "/warmup": warmup,
            "/modify_position": modify_position,
            "/close_position": close_position,
            "/dismiss": lambda _payload: (dismiss_dialogs(), {"ok": True})[1],
        }
        handler = routes.get(self.path)
        if handler is None:
            self._json(404, {"ok": False, "error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
            result = handler(payload)
            self._json(200, result)
        except WinGuiError as exc:
            self._json(503, {"ok": False, "error": str(exc)})
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            self._json(400, {"ok": False, "error": str(exc)})

    def log_message(self, *args):
        return


def main():
    print(f"win-gui listening on {HOST}:{PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
