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
import sys
import time
from decimal import Decimal, InvalidOperation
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
    USER32.IsWindowEnabled.argtypes = [wt.HWND]
    USER32.IsWindowEnabled.restype = wt.BOOL
    USER32.GetForegroundWindow.restype = wt.HWND
    USER32.GetParent.argtypes = [wt.HWND]
    USER32.GetParent.restype = wt.HWND
    USER32.GetDlgCtrlID.argtypes = [wt.HWND]
    USER32.GetDlgCtrlID.restype = ctypes.c_int
    USER32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    USER32.SetForegroundWindow.argtypes = [wt.HWND]
    USER32.BringWindowToTop.argtypes = [wt.HWND]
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

DIALOG_CLASS = "#32770"
SW_SHOW = 5
SW_RESTORE = 9

HOST = os.environ.get("MT5_WIN_GUI_HOST", "127.0.0.1")
PORT = int(os.environ.get("MT5_WIN_GUI_PORT", "8092"))
DIALOG_CLOSE_TIMEOUT = float(os.environ.get("WIN_GUI_DIALOG_TIMEOUT", "1.5"))
FOCUS_TIMEOUT = float(os.environ.get("WIN_GUI_FOCUS_TIMEOUT", "0.8"))
ORDER_DIALOG_TIMEOUT = float(os.environ.get("WIN_GUI_ORDER_DIALOG_TIMEOUT", "2.0"))
SYMBOL_LOAD_TIMEOUT = float(os.environ.get("WIN_GUI_SYMBOL_TIMEOUT", "1.5"))
MARKET_FORM_TIMEOUT = float(os.environ.get("WIN_GUI_MARKET_TIMEOUT", "0.6"))
MODIFY_FORM_TIMEOUT = float(os.environ.get("WIN_GUI_MODIFY_TIMEOUT", "0.6"))
POST_SUBMIT_PROBE = float(os.environ.get("WIN_GUI_POST_SUBMIT_PROBE", "0.35"))


def log_event(event: str, **fields: object) -> None:
    payload: dict[str, object] = {"ts": round(time.time(), 3), "event": event}
    payload.update(fields)
    print(json.dumps(payload, default=str), file=sys.stderr, flush=True)


class WinGuiError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "gui_error",
        submitted: bool = False,
        rejected: bool = False,
        ambiguous: bool = False,
        dialogs: list[dict] | None = None,
        diagnostics: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.submitted = submitted
        self.rejected = rejected
        self.ambiguous = ambiguous
        self.dialogs = list(dialogs or [])
        self.diagnostics = diagnostics or {}

    def as_dict(self) -> dict:
        out: dict[str, object] = {
            "ok": False,
            "error": str(self),
            "code": self.code,
            "submitted": self.submitted,
            "rejected": self.rejected,
            "ambiguous": self.ambiguous,
        }
        if self.dialogs:
            out["dialogs"] = self.dialogs
        if self.diagnostics:
            out["diagnostics"] = self.diagnostics
        return out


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
    if USER32 is None or ENUMPROC is None:
        raise WinGuiError("win32 API is unavailable", code="win32_unavailable")
    windows = []
    callback = ENUMPROC(lambda hwnd, _lparam: (windows.append(hwnd), True)[1])
    USER32.EnumWindows(callback, 0)
    return windows


def child_windows(hwnd):
    if USER32 is None or ENUMPROC is None:
        raise WinGuiError("win32 API is unavailable", code="win32_unavailable")
    children = []
    callback = ENUMPROC(lambda child, _lparam: (children.append(child), True)[1])
    USER32.EnumChildWindows(hwnd, callback, 0)
    return children


def classify_dialog(title: str, text: str) -> str:
    title_l = title.strip().casefold()
    body = f"{title} {text}".casefold()
    if title_l.startswith("order"):
        return "order"
    if title_l.startswith("position:"):
        return "position"
    if "liveupdate" in body or "live update" in body:
        return "liveupdate"
    if any(
        word in body
        for word in ("login", "authorization", "authorize", "sign in", "password")
    ):
        return "login"
    if any(
        word in body
        for word in (
            "timeout",
            "timed out",
            "connection",
            "connecting",
            "network",
            "disconnected",
            "no connection",
            "connection lost",
            "try again",
        )
    ):
        return "connection"
    if any(word in body for word in ("confirm", "confirmation", "are you sure")):
        return "confirmation"
    if any(
        word in body
        for word in (
            "invalid stops",
            "invalid volume",
            "invalid price",
            "not enough money",
            "no money",
            "market closed",
            "trade disabled",
            "trading disabled",
            "off quotes",
            "requote",
            "insufficient",
            "order rejected",
            "request rejected",
            "not allowed",
            "disabled",
        )
    ):
        return "error"
    return "ambiguous"


def dialog_text(hwnd) -> str:
    parts: list[str] = []
    try:
        children = child_windows(hwnd)
    except (WinGuiError, OSError, ctypes.ArgumentError) as exc:
        log_event("dialog_text_failed", hwnd=int(hwnd or 0), error=str(exc))
        return ""
    for child in children:
        if not USER32.IsWindowVisible(child):
            continue
        if class_name(child) != "Static":
            continue
        text = get_text(child).strip()
        if text and text not in parts:
            parts.append(text)
    return " | ".join(parts)


def dialog_info(hwnd) -> dict:
    title = get_text(hwnd).strip()
    text = dialog_text(hwnd)
    return {
        "hwnd": int(hwnd or 0),
        "title": title,
        "text": text,
        "category": classify_dialog(title, text),
    }


def format_dialogs(infos: list[dict]) -> str:
    return "; ".join(
        f"[{info.get('category', 'other')}] "
        f"{info.get('title') or '<untitled>'}: {info.get('text') or ''}".rstrip(": ")
        for info in infos
    )


def visible_dialogs():
    out = []
    if USER32 is None:
        raise WinGuiError("win32 API is unavailable", code="win32_unavailable")
    for hwnd in all_windows():
        if USER32.IsWindowVisible(hwnd) and class_name(hwnd) == DIALOG_CLASS:
            out.append(hwnd)
    return out


def dialog_infos(dialogs=None) -> list[dict]:
    if dialogs is None:
        dialogs = visible_dialogs()
    return [dialog_info(hwnd) for hwnd in dialogs]


def main_window():
    candidates = [
        hwnd
        for hwnd in all_windows()
        if USER32.IsWindowVisible(hwnd)
        and class_name(hwnd) == "MetaQuotes::MetaTrader::5.00"
    ]
    if not candidates:
        raise WinGuiError("MetaTrader main window not found", code="main_not_found")
    return max(
        candidates,
        key=lambda hwnd: (
            (window_rect(hwnd)[2] - window_rect(hwnd)[0])
            * (window_rect(hwnd)[3] - window_rect(hwnd)[1])
        ),
    )


def window_diagnostics() -> dict:
    diag: dict[str, object] = {"dialogs": [], "foreground": None, "main": None}
    safe_errors = (
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        ctypes.ArgumentError,
    )
    try:
        diag["dialogs"] = dialog_infos()
    except safe_errors as exc:
        diag["dialogs_error"] = str(exc)
    try:
        fg = int(USER32.GetForegroundWindow() or 0)
        if fg:
            diag["foreground"] = {
                "hwnd": fg,
                "title": get_text(fg),
                "class": class_name(fg),
            }
    except safe_errors as exc:
        diag["foreground_error"] = str(exc)
    try:
        main = main_window()
        diag["main"] = {
            "hwnd": int(main),
            "visible": bool(USER32.IsWindowVisible(main)),
            "enabled": bool(USER32.IsWindowEnabled(main)),
            "rect": window_rect(main),
        }
    except safe_errors as exc:
        diag["main_error"] = str(exc)
    return diag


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


def find_button(buttons, predicate):
    for button in buttons:
        if predicate(button.text.strip()):
            return button
    return None


def title_has_ticket(title: str, ticket: int) -> bool:
    return re.search(rf"(?<!\d)#{int(ticket)}(?!\d)", title) is not None


def title_has_symbol(title: str, symbol: str) -> bool:
    token = re.escape(symbol.casefold())
    return (
        re.search(rf"(?<![a-z0-9_.]){token}(?![a-z0-9_.])", title.casefold())
        is not None
    )


def _attempt_dismiss(info: dict) -> None:
    dialog = info["hwnd"]
    buttons = controls(dialog)[3]
    if info.get("category") == "liveupdate":
        preferences = ("Later", "Not now", "Remind later", "Cancel", "Close", "No")
    elif info.get("category") in ("confirmation", "login", "connection"):
        preferences = ("No", "Cancel", "Close", "Abort")
    elif info.get("category") == "error":
        preferences = ("OK", "Close", "Cancel")
    else:
        preferences = ("Cancel", "Close", "OK")
    for preference in preferences:
        button = find_button(buttons, lambda text, pref=preference: text == pref)
        if button is not None:
            send(button.hwnd, BM_CLICK)
            return
    USER32.PostMessageW(dialog, WM_CLOSE, 0, 0)


def dismiss_dialogs(timeout: float | None = None, category: str | None = None):
    deadline = time.monotonic() + (
        DIALOG_CLOSE_TIMEOUT if timeout is None else max(0.0, timeout)
    )
    while True:
        infos = dialog_infos(visible_dialogs())
        if category is not None:
            infos = [info for info in infos if info.get("category") == category]
        if not infos:
            return
        if time.monotonic() >= deadline:
            raise WinGuiError(
                f"could not dismiss dialog(s): {format_dialogs(infos)}",
                code="dialog_dismiss_failed",
                dialogs=infos,
                diagnostics=window_diagnostics(),
            )
        for info in infos:
            _attempt_dismiss(info)
        time.sleep(0.03)


def find_dialog(prefix, ticket=None):
    for dialog in visible_dialogs():
        title = get_text(dialog)
        if not title.startswith(prefix):
            continue
        if ticket is not None and not title_has_ticket(title, ticket):
            continue
        return dialog
    wanted = f"{prefix!r}" + (f" #{ticket}" if ticket is not None else "")
    infos = dialog_infos()
    raise WinGuiError(
        f"dialog {wanted} not found; visible dialogs: {format_dialogs(infos)}",
        code="dialog_not_found",
        dialogs=infos,
        diagnostics=window_diagnostics(),
    )


def edit_for_label(labels, edits, label):
    if label not in labels:
        raise WinGuiError(f"label {label!r} not found", code="edit_not_found")
    reference = labels[label]
    candidates = [
        ctrl
        for ctrl in edits
        if ctrl.rect[0] >= reference.rect[2] - 6 and abs(ctrl.cy - reference.cy) <= 15
    ]
    if not candidates:
        raise WinGuiError(
            f"edit control for {label!r} not found", code="edit_not_found"
        )
    return min(
        candidates,
        key=lambda ctrl: (
            abs(ctrl.rect[0] - reference.rect[2]) + abs(ctrl.cy - reference.cy)
        ),
    )


def parse_number(text: object) -> Decimal:
    if isinstance(text, Decimal):
        if not text.is_finite():
            raise ValueError(f"invalid number {text!r}")
        return text
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        text = str(text)
    if not isinstance(text, str):
        raise TypeError(f"invalid number type {type(text).__name__}")
    value = (
        text.strip()
        .replace("\u00a0", "")
        .replace("\u202f", "")
        .replace(" ", "")
        .replace("\u2212", "-")
        .replace("'", "")
    )
    if not value or not re.fullmatch(r"[+-]?[\d.,]+", value):
        raise ValueError(f"invalid number {text!r}")
    negative = value.startswith("-")
    if value[0] in "+-":
        value = value[1:]
    dots = value.count(".")
    commas = value.count(",")
    if dots and commas:
        decimal_sep = "." if value.rfind(".") > value.rfind(",") else ","
        thousands_sep = "," if decimal_sep == "." else "."
        if value.count(decimal_sep) != 1:
            raise ValueError(f"invalid number {text!r}")
        whole, frac = value.split(decimal_sep)
        if thousands_sep:
            whole = whole.replace(thousands_sep, "")
        if not whole.isdigit() or not frac.isdigit():
            raise ValueError(f"invalid number {text!r}")
    elif dots:
        if dots != 1:
            raise ValueError(f"invalid number {text!r}")
        whole, frac = value.split(".")
        if not (whole.isdigit() or whole == "") or not frac.isdigit():
            raise ValueError(f"invalid number {text!r}")
        whole = whole or "0"
    elif commas:
        if commas != 1:
            raise ValueError(f"invalid number {text!r}")
        whole, frac = value.split(",")
        if not (whole.isdigit() or whole == "") or not frac.isdigit():
            raise ValueError(f"invalid number {text!r}")
        whole = whole or "0"
    else:
        if not value.isdigit():
            raise ValueError(f"invalid number {text!r}")
        whole, frac = value, ""
    try:
        parsed = Decimal(f"{whole}.{frac}" if frac else whole)
    except InvalidOperation as exc:
        raise ValueError(f"invalid number {text!r}") from exc
    if negative:
        parsed = -parsed if parsed != 0 else Decimal("-0")
    return parsed


def match_number(
    actual_text: object,
    expected_text: object,
    *,
    digits: int | None = None,
    tolerance: object | None = None,
) -> bool:
    try:
        actual = parse_number(actual_text)
        expected = parse_number(expected_text)
    except ValueError:
        return False
    if actual.is_signed() != expected.is_signed():
        return False
    if tolerance is not None:
        try:
            tol = Decimal(str(tolerance))
        except (InvalidOperation, ValueError):
            return False
        if not tol.is_finite() or tol < 0:
            return False
        return abs(actual - expected) <= tol
    if digits is not None:
        tol = Decimal(1).scaleb(-int(digits)) / Decimal(2)
        return abs(actual - expected) <= tol
    return actual == expected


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


def _check_deadline(
    deadline_ms: float | None,
    stage: str,
    *,
    submitted: bool = False,
    code: str = "deadline_expired",
) -> float | None:
    if deadline_ms is None:
        return None
    remaining_ms = float(deadline_ms) - time.time() * 1000.0
    if remaining_ms <= 0:
        raise WinGuiError(
            f"deadline expired at {stage}",
            code=code,
            submitted=submitted,
            diagnostics=window_diagnostics(),
        )
    return remaining_ms / 1000.0


def _require_foreground(main: int, stage: str) -> None:
    fg = int(USER32.GetForegroundWindow() or 0)
    if fg != int(main):
        raise WinGuiError(
            f"MetaTrader main window {int(main)} is not foreground at {stage} "
            f"(foreground={fg})",
            code="main_not_foreground",
            dialogs=dialog_infos(),
            diagnostics=window_diagnostics(),
        )


def focus_main():
    if USER32 is None:
        raise WinGuiError("win32 API is unavailable", code="win32_unavailable")
    dialogs = visible_dialogs()
    if dialogs:
        infos = dialog_infos(dialogs)
        try:
            dismiss_dialogs()
        except WinGuiError as exc:
            raise WinGuiError(
                f"main window blocked by dialog(s): {format_dialogs(infos)}",
                code="blocked_by_dialog",
                dialogs=exc.dialogs or infos,
                diagnostics=window_diagnostics(),
            ) from exc
        remaining = dialog_infos()
        if remaining:
            raise WinGuiError(
                f"main window blocked by dialog(s): {format_dialogs(remaining)}",
                code="blocked_by_dialog",
                dialogs=remaining,
                diagnostics=window_diagnostics(),
            )
    main = main_window()
    if not USER32.IsWindowVisible(main):
        raise WinGuiError(
            f"MetaTrader main window {int(main)} is not visible",
            code="main_not_visible",
            diagnostics=window_diagnostics(),
        )
    if not USER32.IsWindowEnabled(main):
        raise WinGuiError(
            f"MetaTrader main window {int(main)} is disabled",
            code="main_disabled",
            dialogs=dialog_infos(),
            diagnostics=window_diagnostics(),
        )
    try:
        if hasattr(USER32, "IsIconic") and USER32.IsIconic(main):
            USER32.ShowWindow(main, SW_RESTORE)
        else:
            USER32.ShowWindow(main, SW_SHOW)
    except Exception as exc:
        raise WinGuiError(
            f"ShowWindow failed for main window {int(main)}: {exc}",
            code="focus_failed",
            diagnostics=window_diagnostics(),
        ) from exc
    try:
        set_fg_result = USER32.SetForegroundWindow(main)
    except Exception as exc:
        raise WinGuiError(
            f"SetForegroundWindow failed for main window {int(main)}: {exc}",
            code="focus_failed",
            diagnostics=window_diagnostics(),
        ) from exc
    try:
        if hasattr(USER32, "BringWindowToTop"):
            USER32.BringWindowToTop(main)
    except (OSError, ctypes.ArgumentError) as exc:
        log_event("bring_to_top_failed", hwnd=int(main), error=str(exc))
    deadline = time.monotonic() + FOCUS_TIMEOUT
    fg = 0
    while time.monotonic() < deadline:
        fg = int(USER32.GetForegroundWindow() or 0)
        if fg == int(main) and USER32.IsWindowEnabled(main):
            return main
        time.sleep(0.02)
        USER32.SetForegroundWindow(main)
    raise WinGuiError(
        f"MetaTrader main window {int(main)} could not be foreground "
        f"(foreground={fg}, set_foreground={int(set_fg_result or 0)})",
        code="focus_failed",
        dialogs=dialog_infos(),
        diagnostics=window_diagnostics(),
    )


def open_order_dialog(deadline_ms: float | None = None):
    _check_deadline(deadline_ms, "open order dialog")
    if visible_dialogs():
        infos = dialog_infos()
        try:
            dismiss_dialogs()
        except WinGuiError as exc:
            raise WinGuiError(
                f"order dialog blocked by dialog(s): {format_dialogs(infos)}",
                code="blocked_by_dialog",
                dialogs=exc.dialogs or infos,
                diagnostics=window_diagnostics(),
            ) from exc
    main = focus_main()
    _require_foreground(main, "before F9")
    _check_deadline(deadline_ms, "before F9")
    USER32.keybd_event(VK_F9, 0, 0, 0)
    USER32.keybd_event(VK_F9, 0, 2, 0)
    wait = ORDER_DIALOG_TIMEOUT
    remaining = _check_deadline(deadline_ms, "waiting for order dialog")
    if remaining is not None:
        wait = min(wait, remaining)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        infos = dialog_infos()
        for info in infos:
            if info["category"] == "order":
                return info["hwnd"]
            if info["category"] in (
                "error",
                "login",
                "connection",
                "confirmation",
            ):
                raise WinGuiError(
                    f"blocking dialog after F9: {format_dialogs([info])}",
                    code="blocked_by_dialog",
                    dialogs=infos,
                    diagnostics=window_diagnostics(),
                )
        time.sleep(0.01)
    raise WinGuiError(
        f"order dialog did not open; visible dialogs: {format_dialogs(dialog_infos())}",
        code="order_dialog_timeout",
        dialogs=dialog_infos(),
        diagnostics=window_diagnostics(),
    )


def set_symbol(dialog, symbol):
    labels, edits, combos, _buttons, _statics = controls(dialog)
    if not combos:
        raise WinGuiError("symbol combo not found", code="edit_not_found")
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
        raise WinGuiError("symbol edit not found", code="edit_not_found")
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
    deadline = time.time() + SYMBOL_LOAD_TIMEOUT
    while time.time() < deadline:
        title = get_text(dialog)
        labels, _edits, _combos, _buttons, _statics = controls(dialog)
        required = ("Volume:", "Stop Loss:", "Take Profit:", "Comment:")
        if title_has_symbol(title, symbol) and all(name in labels for name in required):
            return
        time.sleep(0.01)
    raise WinGuiError(
        f"symbol {symbol!r} did not load order form; title={get_text(dialog)!r}",
        code="symbol_load_failed",
        diagnostics=window_diagnostics(),
    )


def select_market_execution(dialog):
    _labels, _edits, _combos, buttons, _statics = controls(dialog)
    button = find_button(buttons, lambda text: text == "Market Execution")
    if button is None:
        raise WinGuiError(
            "Market Execution sidebar button not found", code="submit_button_not_found"
        )
    send(button.hwnd, BM_CLICK)
    deadline = time.time() + MARKET_FORM_TIMEOUT
    while time.time() < deadline:
        _labels, _edits, _combos, buttons, _statics = controls(dialog)
        if find_button(buttons, lambda text: text == "Buy by Market") and find_button(
            buttons, lambda text: text == "Sell by Market"
        ):
            return
        time.sleep(0.01)
    raise WinGuiError(
        "market execution form did not become active",
        code="submit_button_not_found",
    )


def fill_and_verify_order(
    dialog,
    volume,
    sl,
    tp,
    *,
    digits: int | None = None,
    volume_step: object | None = None,
    deadline_ms: float | None = None,
):
    try:
        volume_tol = (
            Decimal(str(volume_step)) / Decimal(1000)
            if volume_step
            else Decimal("1e-9")
        )
    except (InvalidOperation, ValueError) as exc:
        raise WinGuiError(
            f"invalid volume_step {volume_step!r}", code="validation_error"
        ) from exc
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
    _check_deadline(deadline_ms, "verify order fields")
    labels, edits, _combos, buttons, _statics = controls(dialog)
    for label, value in (
        ("Volume:", volume),
        ("Stop Loss:", sl),
        ("Take Profit:", tp),
    ):
        edit = edit_for_label(labels, edits, label)
        actual = get_text(edit.hwnd)
        if label == "Volume:":
            matched = match_number(actual, value, tolerance=volume_tol)
        else:
            matched = match_number(actual, value, digits=digits)
        if not matched:
            raise WinGuiError(
                f"{label} readback {actual!r} != {value!r}",
                code="readback_mismatch",
            )
    comment = edit_for_label(labels, edits, "Comment:")
    if get_text(comment.hwnd).strip():
        raise WinGuiError("comment field is not empty", code="readback_mismatch")
    return buttons


def _probe_post_submit(
    deadline_ms: float | None = None,
) -> dict | None:
    wait = POST_SUBMIT_PROBE
    remaining = _check_deadline(deadline_ms, "post-submit probe")
    if remaining is not None:
        wait = min(wait, remaining)
    deadline = time.monotonic() + max(0.0, wait)
    while True:
        for info in dialog_infos():
            if info["category"] in (
                "error",
                "ambiguous",
                "login",
                "connection",
                "confirmation",
            ):
                return info
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.02)


def _raise_for_post_submit_dialog(info: dict) -> None:
    if info["category"] == "error":
        raise WinGuiError(
            f"broker rejected order via dialog: {info['title']}: {info['text']}",
            code="broker_rejected",
            submitted=True,
            rejected=True,
            dialogs=[info],
            diagnostics=window_diagnostics(),
        )
    raise WinGuiError(
        f"blocking dialog after submit: {format_dialogs([info])}",
        code="dialog_blocked",
        submitted=True,
        rejected=False,
        ambiguous=True,
        dialogs=[info],
        diagnostics=window_diagnostics(),
    )


def order(payload, deadline_ms: float | None = None):
    started = time.perf_counter()
    try:
        symbol = str(payload["symbol"]).strip()
        side = str(payload["side"]).strip().lower()
        volume = str(payload["volume"])
        sl = str(payload["sl"])
        tp = str(payload["tp"])
        if side not in ("buy", "sell"):
            raise ValueError(f"invalid side {side!r}")
        if not symbol or '"' in symbol or "\n" in symbol:
            raise ValueError("invalid symbol")
        if parse_number(volume) <= 0:
            raise ValueError("volume must be > 0")
        if parse_number(sl) < 0 or parse_number(tp) < 0:
            raise ValueError("SL/TP must be non-negative")
    except (KeyError, ValueError) as exc:
        raise WinGuiError(str(exc), code="validation_error") from exc
    digits = payload.get("digits")
    if digits is not None:
        digits = int(digits)
    volume_step = payload.get("volume_step")
    _check_deadline(deadline_ms, "order validation")
    dialog = open_order_dialog(deadline_ms)
    submitted = False
    try:
        set_symbol(dialog, symbol)
        select_market_execution(dialog)
        _check_deadline(deadline_ms, "fill order")
        buttons = fill_and_verify_order(
            dialog,
            volume,
            sl,
            tp,
            digits=digits,
            volume_step=volume_step,
            deadline_ms=deadline_ms,
        )
        name = "Buy by Market" if side == "buy" else "Sell by Market"
        button = find_button(buttons, lambda text: text == name)
        if button is None:
            raise WinGuiError(
                f"submit button {name!r} not found",
                code="submit_button_not_found",
            )
        _check_deadline(deadline_ms, "submit order")
        submitted = True
        send(button.hwnd, BM_CLICK)
        probe = _probe_post_submit(deadline_ms)
        if probe is not None:
            _raise_for_post_submit_dialog(probe)
        return {
            "ok": True,
            "submitted": True,
            "latency_ms": round((time.perf_counter() - started) * 1000.0, 1),
        }
    except WinGuiError as exc:
        if submitted and not exc.submitted:
            exc.submitted = True
        if exc.submitted and not exc.rejected:
            exc.ambiguous = True
        raise
    except Exception as exc:
        raise WinGuiError(
            str(exc),
            code="gui_error",
            submitted=submitted,
            rejected=False,
            ambiguous=submitted,
            diagnostics=window_diagnostics(),
        ) from exc
    finally:
        try:
            dismiss_dialogs()
        except WinGuiError as exc:
            log_event(
                "dismiss_failed",
                operation="order",
                error=str(exc),
                dialogs=exc.dialogs,
            )


def warmup(payload):
    started = time.perf_counter()
    symbol = str(payload.get("symbol", "")).strip()
    if not symbol:
        raise WinGuiError("warmup requires symbol", code="validation_error")
    dialog = open_order_dialog()
    try:
        set_symbol(dialog, symbol)
        select_market_execution(dialog)
        return {
            "ok": True,
            "latency_ms": round((time.perf_counter() - started) * 1000.0, 1),
        }
    finally:
        try:
            dismiss_dialogs()
        except WinGuiError as exc:
            log_event(
                "dismiss_failed",
                operation="warmup",
                error=str(exc),
                dialogs=exc.dialogs,
            )


def modify_position(payload, deadline_ms: float | None = None):
    started = time.perf_counter()
    try:
        ticket = int(payload["ticket"])
        if ticket <= 0:
            raise ValueError("ticket must be > 0")
        sl = str(payload["sl"])
        tp = str(payload["tp"])
        parse_number(sl)
        parse_number(tp)
        if parse_number(sl) < 0 or parse_number(tp) < 0:
            raise ValueError("SL/TP must be non-negative")
        current_sl = str(payload.get("current_sl_text") or payload["current_sl"])
        current_tp = str(payload.get("current_tp_text") or payload["current_tp"])
        parse_number(current_sl)
        parse_number(current_tp)
    except (KeyError, ValueError) as exc:
        raise WinGuiError(str(exc), code="validation_error") from exc
    digits = payload.get("digits")
    if digits is not None:
        digits = int(digits)
    _check_deadline(deadline_ms, "modify validation")
    dialog = find_dialog("Position:", ticket)
    submitted = False
    try:
        labels, edits, _combos, buttons, _statics = controls(dialog)
        button = find_button(buttons, lambda text: text == "Modify Position")
        if button is None:
            raise WinGuiError(
                "Modify Position button not found", code="submit_button_not_found"
            )
        send(button.hwnd, BM_CLICK)
        deadline = time.time() + MODIFY_FORM_TIMEOUT
        while time.time() < deadline:
            labels, edits, _combos, buttons, _statics = controls(dialog)
            if "Stop Loss:" in labels and find_button(
                buttons,
                lambda text: (
                    text.startswith("Modify #") and title_has_ticket(text, ticket)
                ),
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
            if not match_number(actual, expected, digits=digits):
                raise WinGuiError(
                    f"{label} current {actual!r} != {expected!r}",
                    code="readback_mismatch",
                )
        for label, value in (("Stop Loss:", sl), ("Take Profit:", tp)):
            edit = edit_for_label(labels, edits, label)
            set_field_value(edit.hwnd, value)
            time.sleep(0.01)
        _check_deadline(deadline_ms, "verify modify fields")
        labels, edits, _combos, buttons, _statics = controls(dialog)
        for label, value in (("Stop Loss:", sl), ("Take Profit:", tp)):
            edit = edit_for_label(labels, edits, label)
            actual = get_text(edit.hwnd)
            if not match_number(actual, value, digits=digits):
                raise WinGuiError(
                    f"{label} readback {actual!r} != {value!r}",
                    code="readback_mismatch",
                )
        button = find_button(
            buttons,
            lambda text: text.startswith("Modify #") and title_has_ticket(text, ticket),
        )
        if button is None:
            raise WinGuiError(
                "Modify submit button not found", code="submit_button_not_found"
            )
        _check_deadline(deadline_ms, "submit modify")
        submitted = True
        send(button.hwnd, BM_CLICK)
        probe = _probe_post_submit(deadline_ms)
        if probe is not None:
            _raise_for_post_submit_dialog(probe)
        return {
            "ok": True,
            "submitted": True,
            "latency_ms": round((time.perf_counter() - started) * 1000.0, 1),
        }
    except WinGuiError as exc:
        if submitted and not exc.submitted:
            exc.submitted = True
        if exc.submitted and not exc.rejected:
            exc.ambiguous = True
        raise
    except Exception as exc:
        raise WinGuiError(
            str(exc),
            code="gui_error",
            submitted=submitted,
            rejected=False,
            ambiguous=submitted,
            diagnostics=window_diagnostics(),
        ) from exc
    finally:
        try:
            dismiss_dialogs()
        except WinGuiError as exc:
            log_event(
                "dismiss_failed",
                operation="modify",
                error=str(exc),
                dialogs=exc.dialogs,
            )


def close_position(payload, deadline_ms: float | None = None):
    started = time.perf_counter()
    try:
        ticket = int(payload["ticket"])
        if ticket <= 0:
            raise ValueError("ticket must be > 0")
        expected_volume = str(payload.get("expected_volume", payload["volume"]))
        volume = str(payload["volume"])
        if parse_number(volume) <= 0 or parse_number(expected_volume) <= 0:
            raise ValueError("volume must be > 0")
    except (KeyError, ValueError) as exc:
        raise WinGuiError(str(exc), code="validation_error") from exc
    volume_step = payload.get("volume_step")
    try:
        volume_tol = (
            Decimal(str(volume_step)) / Decimal(1000)
            if volume_step
            else Decimal("1e-9")
        )
    except (InvalidOperation, ValueError) as exc:
        raise WinGuiError(
            f"invalid volume_step {volume_step!r}", code="validation_error"
        ) from exc
    _check_deadline(deadline_ms, "close validation")
    dialog = find_dialog("Position:", ticket)
    submitted = False
    try:
        labels, edits, _combos, buttons, _statics = controls(dialog)
        edit = edit_for_label(labels, edits, "Volume:")
        actual = get_text(edit.hwnd)
        if not match_number(actual, expected_volume, tolerance=volume_tol):
            raise WinGuiError(
                f"close volume {actual!r} != {expected_volume!r}",
                code="readback_mismatch",
            )
        button = find_button(
            buttons,
            lambda text: text.startswith("Close #") and title_has_ticket(text, ticket),
        )
        if button is None:
            raise WinGuiError(
                "Close submit button not found", code="submit_button_not_found"
            )
        _check_deadline(deadline_ms, "submit close")
        submitted = True
        send(button.hwnd, BM_CLICK)
        probe = _probe_post_submit(deadline_ms)
        if probe is not None:
            _raise_for_post_submit_dialog(probe)
        return {
            "ok": True,
            "submitted": True,
            "latency_ms": round((time.perf_counter() - started) * 1000.0, 1),
        }
    except WinGuiError as exc:
        if submitted and not exc.submitted:
            exc.submitted = True
        if exc.submitted and not exc.rejected:
            exc.ambiguous = True
        raise
    except Exception as exc:
        raise WinGuiError(
            str(exc),
            code="gui_error",
            submitted=submitted,
            rejected=False,
            ambiguous=submitted,
            diagnostics=window_diagnostics(),
        ) from exc
    finally:
        try:
            dismiss_dialogs()
        except WinGuiError as exc:
            log_event(
                "dismiss_failed",
                operation="close",
                error=str(exc),
                dialogs=exc.dialogs,
            )


def check_ready() -> dict:
    if USER32 is None:
        raise WinGuiError("win32 API is unavailable", code="win32_unavailable")
    dialogs = dialog_infos()
    if any(d.get("category") == "liveupdate" for d in dialogs):
        try:
            dismiss_dialogs(category="liveupdate")
        except WinGuiError as exc:
            log_event("liveupdate_dismiss_failed", error=str(exc), dialogs=exc.dialogs)
        dialogs = dialog_infos()
    if dialogs:
        raise WinGuiError(
            f"blocking dialog(s): {format_dialogs(dialogs)}",
            code="blocking_dialog",
            dialogs=dialogs,
            diagnostics=window_diagnostics(),
        )
    main = main_window()
    if not USER32.IsWindowVisible(main):
        raise WinGuiError(
            f"MetaTrader main window {int(main)} is not visible",
            code="main_not_visible",
            diagnostics=window_diagnostics(),
        )
    if not USER32.IsWindowEnabled(main):
        raise WinGuiError(
            f"MetaTrader main window {int(main)} is disabled",
            code="main_disabled",
            diagnostics=window_diagnostics(),
        )
    fg = int(USER32.GetForegroundWindow() or 0)
    if fg != int(main):
        raise WinGuiError(
            f"MetaTrader main window {int(main)} is not foreground (foreground={fg})",
            code="main_not_foreground",
            diagnostics=window_diagnostics(),
        )
    return {"main": int(main), "foreground": fg}


def status_payload() -> dict:
    diag = window_diagnostics()
    return {
        "ok": True,
        "dialogs": diag.get("dialogs", []),
        "foreground": diag.get("foreground"),
        "main": diag.get("main"),
    }


def _error_status(exc: WinGuiError) -> int:
    if exc.rejected or exc.code == "broker_rejected":
        return 422
    if exc.submitted or exc.ambiguous:
        return 503
    if exc.code == "deadline_expired":
        return 408
    if exc.code in (
        "validation_error",
        "dialog_not_found",
        "edit_not_found",
        "readback_mismatch",
        "submit_button_not_found",
        "blocked_by_dialog",
    ):
        return 400
    return 503


class Handler(BaseHTTPRequestHandler):
    server_version = "hermes-quant-win-gui/0.2.0"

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

    def _deadline_ms(self) -> int | None:
        raw = self.headers.get("X-Deadline-Ms")
        if raw is None or not str(raw).strip():
            return None
        try:
            return int(str(raw).strip())
        except ValueError as exc:
            raise ValueError(f"invalid X-Deadline-Ms {raw!r}") from exc

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            try:
                info = check_ready()
                self._json(
                    200,
                    {
                        "ok": True,
                        "status": "ok",
                        "service": "mt5-win-gui",
                        **info,
                    },
                )
            except WinGuiError as exc:
                log_event(
                    "health_failed",
                    error=str(exc),
                    code=exc.code,
                    dialogs=exc.dialogs,
                    diagnostics=exc.diagnostics,
                )
                self._json(503, exc.as_dict())
            except (
                OSError,
                RuntimeError,
                ValueError,
                TypeError,
                AttributeError,
                ctypes.ArgumentError,
            ) as exc:
                log_event("health_failed", error=str(exc))
                self._json(503, {"ok": False, "error": str(exc)})
            return
        if path == "/status":
            try:
                self._json(200, status_payload())
            except WinGuiError as exc:
                log_event("status_failed", error=str(exc), code=exc.code)
                self._json(503, exc.as_dict())
            return
        self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        try:
            deadline_ms = self._deadline_ms()
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(payload, dict):
                raise TypeError("request body must be a JSON object")
            if path == "/order":
                result = order(payload, deadline_ms=deadline_ms)
            elif path == "/warmup":
                result = warmup(payload)
            elif path == "/modify_position":
                result = modify_position(payload, deadline_ms=deadline_ms)
            elif path == "/close_position":
                result = close_position(payload, deadline_ms=deadline_ms)
            elif path == "/dismiss":
                dismiss_dialogs()
                result = {"ok": True}
            else:
                self._json(404, {"ok": False, "error": "not found"})
                return
            self._json(200, result)
        except WinGuiError as exc:
            status = _error_status(exc)
            log_event(
                "request_failed",
                path=path,
                status=status,
                error=str(exc),
                code=exc.code,
                submitted=exc.submitted,
                rejected=exc.rejected,
                dialogs=exc.dialogs,
                diagnostics=exc.diagnostics,
            )
            self._json(status, exc.as_dict())
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            log_event("request_invalid", path=path, error=str(exc))
            self._json(
                400,
                {
                    "ok": False,
                    "error": str(exc),
                    "code": "validation_error",
                    "submitted": False,
                },
            )
        except (OSError, RuntimeError, AttributeError, ctypes.ArgumentError) as exc:
            log_event("request_error", path=path, error=str(exc))
            self._json(
                503,
                {
                    "ok": False,
                    "error": str(exc),
                    "code": "gui_error",
                    "ambiguous": True,
                },
            )

    def log_message(self, fmt, *args):
        print(f"win-gui: {fmt % args}", file=sys.stderr, flush=True)


def main():
    print(f"win-gui listening on {HOST}:{PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
