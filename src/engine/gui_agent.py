"""HTTP GUI automation agent for MetaTrader 5 (HERETIC order transport).

Runs on Linux inside the mt5 container. Order placement and Position dialog
actions are delegated to the Win32 helper (win_gui.py) running in the same
container under Wine; this agent only locates the Trade tab row with OCR and
opens the context-menu dialog for close/modify.
"""

from __future__ import annotations

import contextvars
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DISPLAY = os.environ.get("DISPLAY", ":0")
HOST = os.environ.get("MT5_GUI_AGENT_HOST", "0.0.0.0")
PORT = int(os.environ.get("MT5_GUI_AGENT_PORT", "8091"))
WINDOW_NAME = os.environ.get("MT5_GUI_WINDOW_NAME", "MetaTrader")
WIN_GUI_URL = os.environ.get("WIN_GUI_URL", "http://127.0.0.1:8092").rstrip("/")
WIN_GUI_TIMEOUT = float(os.environ.get("WIN_GUI_TIMEOUT", "10"))
GUI_LOCK_WAIT = float(os.environ.get("GUI_LOCK_WAIT", "10"))
GUI_STATUS_TIMEOUT = float(os.environ.get("GUI_STATUS_TIMEOUT", "2.5"))

OCR_SCALE = 2.0
GUI_LOCK = threading.Lock()
TMP_DIR = Path("/tmp/hermes-quant-gui")
_REQUEST_DEADLINE_MS: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "gui_deadline_ms", default=None
)
_REQUEST_OPERATION_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "gui_operation_id", default=None
)


def log_event(event: str, **fields: object) -> None:
    payload: dict[str, object] = {"ts": round(time.time(), 3), "event": event}
    payload.update(fields)
    print(json.dumps(payload, default=str), file=sys.stderr, flush=True)


class GuiError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str = "gui_error",
        submitted: bool = False,
        rejected: bool = False,
        ambiguous: bool = False,
        details: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.submitted = submitted
        self.rejected = rejected
        self.ambiguous = ambiguous
        self.details = details or {}

    def as_dict(self) -> dict:
        out: dict[str, object] = {
            "ok": False,
            "error": str(self),
            "code": self.code,
            "submitted": self.submitted,
            "rejected": self.rejected,
            "ambiguous": self.ambiguous,
        }
        for key in ("dialogs", "diagnostics"):
            if key in self.details:
                out[key] = self.details[key]
        return out


def _gui_error_status(exc: GuiError) -> int:
    if exc.status is not None:
        return exc.status
    if exc.rejected or exc.code == "broker_rejected":
        return 422
    if exc.ambiguous or (exc.submitted and not exc.rejected):
        return 503
    if exc.code == "deadline_expired":
        return 408
    if exc.code in ("validation_error",):
        return 400
    return 503


def _deadline_ms() -> int | None:
    return _REQUEST_DEADLINE_MS.get()


def _remaining_before_deadline() -> float | None:
    deadline = _deadline_ms()
    if deadline is None:
        return None
    return (float(deadline) - time.time() * 1000.0) / 1000.0


def _check_deadline(stage: str, *, submitted: bool = False) -> float | None:
    remaining = _remaining_before_deadline()
    if remaining is not None and remaining <= 0:
        raise GuiError(
            f"deadline expired at {stage}",
            status=408,
            code="deadline_expired",
            submitted=submitted,
        )
    return remaining


def _finite_decimal(value: object, label: str) -> Decimal:
    try:
        parsed = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError) as exc:
        raise ValueError(f"{label} must be a number") from exc
    if not parsed.is_finite():
        raise ValueError(f"{label} must be finite")
    return parsed


def _positive_decimal(value: object, label: str) -> Decimal:
    parsed = _finite_decimal(value, label)
    if parsed <= 0:
        raise ValueError(f"{label} must be > 0")
    return parsed


def _nonnegative_decimal(value: object, label: str) -> Decimal:
    parsed = _finite_decimal(value, label)
    if parsed < 0:
        raise ValueError(f"{label} must be >= 0")
    return parsed


@dataclass(frozen=True)
class Geometry:
    x: int
    y: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height


@dataclass(frozen=True)
class Token:
    text: str
    left: float
    top: float
    right: float
    bottom: float

    @property
    def x(self) -> float:
        return (self.left + self.right) / 2.0

    @property
    def y(self) -> float:
        return (self.top + self.bottom) / 2.0


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.casefold())


def title_has_ticket(title: str, ticket: int) -> bool:
    return re.search(rf"(?<!\d)#{int(ticket)}(?!\d)", title) is not None


def parse_tsv(text: str, geom: Geometry, scale: float) -> list[Token]:
    tokens: list[Token] = []
    lines = text.splitlines()
    if not lines:
        return tokens
    for line in lines[1:]:
        cols = line.split("\t")
        if len(cols) < 12:
            continue
        word = cols[11].strip()
        if not word:
            continue
        left = geom.x + int(cols[6]) / scale
        top = geom.y + int(cols[7]) / scale
        width = int(cols[8]) / scale
        height = int(cols[9]) / scale
        tokens.append(Token(word, left, top, left + width, top + height))
    return tokens


def find_ticket(tokens: list[Token], ticket: int) -> Token:
    wanted = str(ticket)
    for token in tokens:
        if norm(token.text) == wanted:
            return token
    lines: dict[int, list[Token]] = {}
    for token in tokens:
        lines.setdefault(int(token.y // 8), []).append(token)
    for line in lines.values():
        ordered = sorted(line, key=lambda token: token.left)
        joined = ""
        spans: list[tuple[int, int, Token]] = []
        for token in ordered:
            piece = norm(token.text)
            spans.append((len(joined), len(joined) + len(piece), token))
            joined += piece
        pos = joined.find(wanted)
        if pos < 0:
            continue
        for start, end, token in spans:
            if start <= pos < end:
                return token
    raise GuiError(f"position ticket {ticket} not found in Trade tab")


def win_gui_call(
    path: str, payload: dict | None = None, timeout: float | None = None
) -> dict:
    url = f"{WIN_GUI_URL}{path}"
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"} if data is not None else {}
    configured_timeout = max(
        0.05, float(WIN_GUI_TIMEOUT if timeout is None else timeout)
    )
    request_deadline = _deadline_ms()
    win_deadline_ms = int((time.time() + max(0.05, configured_timeout - 0.25)) * 1000.0)
    if request_deadline is not None:
        win_deadline_ms = min(win_deadline_ms, int(request_deadline))
    headers["X-Deadline-Ms"] = str(win_deadline_ms)
    operation_id = _REQUEST_OPERATION_ID.get()
    if operation_id:
        headers["X-Operation-Id"] = operation_id
    req = urllib.request.Request(
        url,
        data=data,
        method="GET" if payload is None else "POST",
        headers=headers,
    )
    timeout_value = configured_timeout
    remaining = _remaining_before_deadline()
    if remaining is not None:
        timeout_value = min(timeout_value, max(0.5, remaining + 0.25))
    mutation = path in ("/order", "/modify_position", "/close_position")
    try:
        with urllib.request.urlopen(req, timeout=timeout_value) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode(errors="replace").strip()
        finally:
            try:
                exc.close()
            except OSError as close_exc:
                log_event("http_error_close_failed", error=str(close_exc))
        try:
            parsed = json.loads(detail) if detail else {}
        except json.JSONDecodeError:
            parsed = {}
        out = parsed if isinstance(parsed, dict) else {}
        message = out.get("error") or detail or f"HTTP {exc.code}"
        submitted = bool(out.get("submitted", False))
        rejected = bool(out.get("rejected", False))
        ambiguous = bool(out.get("ambiguous", False))
        if exc.code >= 500 and not rejected:
            ambiguous = True
        raise GuiError(
            f"win-gui {path}: HTTP {exc.code}: {message}",
            status=exc.code,
            code=str(out.get("code") or "win_gui_http_error"),
            submitted=submitted,
            rejected=rejected,
            ambiguous=ambiguous,
            details=out or {"raw": detail},
        ) from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise GuiError(
            f"win-gui {path}: {exc}",
            status=503,
            code="win_gui_unavailable",
            ambiguous=mutation,
        ) from exc
    try:
        out = json.loads(body or b"{}")
    except json.JSONDecodeError as exc:
        raise GuiError(
            f"win-gui {path}: invalid JSON response",
            status=503,
            code="win_gui_protocol_error",
            ambiguous=mutation,
        ) from exc
    if not isinstance(out, dict):
        raise GuiError(
            f"win-gui {path}: non-object JSON response",
            status=503,
            code="win_gui_protocol_error",
            ambiguous=mutation,
        )
    if out.get("ok") is not True:
        rejected = bool(out.get("rejected", False))
        submitted = bool(out.get("submitted", False))
        ambiguous = bool(out.get("ambiguous", False))
        raise GuiError(
            f"win-gui {path}: {out.get('error', 'request failed')}",
            status=int(out.get("status", 503 if ambiguous else 400)),
            code=str(out.get("code") or "win_gui_error"),
            submitted=submitted,
            rejected=rejected,
            ambiguous=ambiguous,
            details=out,
        )
    return out


class GuiDriver:
    def __init__(self) -> None:
        TMP_DIR.mkdir(parents=True, exist_ok=True)
        self.env = {**os.environ, "DISPLAY": DISPLAY}
        self._main_id = 0
        self._seq = 0
        self._trade_row: tuple[float, float] | None = None
        self._menu_offsets: dict[str, tuple[float, float]] = {}

    def _proc(
        self, argv: list[str], timeout: float = 10.0
    ) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                argv,
                capture_output=True,
                timeout=timeout,
                env=self.env,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GuiError(f"{Path(argv[0]).name} failed: {exc}") from exc

    def _run(self, argv: list[str], timeout: float = 10.0) -> str:
        proc = self._proc(argv, timeout=timeout)
        if proc.returncode != 0:
            err = proc.stderr.decode(errors="replace").strip()
            raise GuiError(f"{Path(argv[0]).name} failed: {err}")
        return proc.stdout.decode(errors="replace")

    def _xdo(self, *args: object, check: bool = True, timeout: float = 8.0) -> str:
        proc = self._proc(["xdotool", *map(str, args)], timeout=timeout)
        if check and proc.returncode != 0:
            err = proc.stderr.decode(errors="replace").strip()
            raise GuiError(f"xdotool {' '.join(map(str, args))} failed: {err}")
        return proc.stdout.decode(errors="replace").strip()

    def click(self, x: float, y: float, button: int = 1) -> None:
        self._xdo("mousemove", round(x), round(y), "click", button)
        time.sleep(0.012)

    def key(self, *chords: str) -> None:
        self._xdo("key", "--clearmodifiers", "--delay", "5", *chords)
        time.sleep(0.01)

    def active_window(self) -> int:
        proc = self._proc(["xdotool", "getactivewindow"], timeout=3.0)
        if proc.returncode != 0:
            return 0
        lines = proc.stdout.decode(errors="replace").strip().splitlines()
        if not lines:
            return 0
        try:
            return int(lines[0])
        except ValueError:
            return 0

    def window_name(self, wid: int) -> str:
        proc = self._proc(["xdotool", "getwindowname", str(wid)], timeout=3.0)
        if proc.returncode != 0:
            raise GuiError(f"could not read title for window {wid}")
        return proc.stdout.decode(errors="replace").strip()

    def geometry(self, wid: int) -> Geometry:
        out = self._run(["xwininfo", "-id", hex(wid)], timeout=5.0)
        values: dict[str, int] = {}
        for key, pattern in (
            ("x", r"Absolute upper-left X:\s+(-?\d+)"),
            ("y", r"Absolute upper-left Y:\s+(-?\d+)"),
            ("width", r"Width:\s+(\d+)"),
            ("height", r"Height:\s+(\d+)"),
        ):
            match = re.search(pattern, out)
            if match is None:
                raise GuiError(f"xwininfo missing {key} for window {wid}")
            values[key] = int(match.group(1))
        return Geometry(**values)

    def focus(self, wid: int) -> None:
        self._xdo("windowraise", wid, check=False)
        proc = self._proc(
            ["xdotool", "windowactivate", "--sync", str(wid)], timeout=4.0
        )
        if proc.returncode != 0:
            self._xdo("windowfocus", "--sync", wid, check=False)
        time.sleep(0.02)

    def main_window(self) -> int:
        if self._main_id:
            try:
                geom = self.geometry(self._main_id)
                if geom.width >= 400 and geom.height >= 300:
                    return self._main_id
            except GuiError:
                self._main_id = 0
        candidates: set[int] = set()
        searches = (
            ("--name", WINDOW_NAME),
            ("--class", WINDOW_NAME),
            ("--classname", "terminal64.exe"),
            ("--name", "MetaTrader"),
            ("--class", "terminal64.exe"),
        )
        for option, pattern in searches:
            proc = self._proc(
                ["xdotool", "search", "--onlyvisible", option, pattern], timeout=4.0
            )
            if proc.returncode != 0:
                continue
            for line in proc.stdout.decode(errors="replace").splitlines():
                line = line.strip()
                if line.isdigit():
                    candidates.add(int(line))
        best = 0
        best_area = 0
        for wid in candidates:
            try:
                geom = self.geometry(wid)
            except GuiError:
                continue
            if geom.width < 400 or geom.height < 300:
                continue
            area = geom.width * geom.height
            if area > best_area:
                best = wid
                best_area = area
        if not best:
            raise GuiError("MetaTrader window not found")
        self._main_id = best
        return best

    def wait_new_dialog(self, previous: int, timeout: float = 5.0) -> int:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            current = self.active_window()
            if current and current != previous:
                try:
                    geom = self.geometry(current)
                except GuiError:
                    geom = None
                if geom is not None and geom.width >= 300 and geom.height >= 250:
                    return current
            time.sleep(0.02)
        raise GuiError("terminal dialog did not open")

    def clear_dialogs(self, main: int) -> None:
        try:
            win_gui_call("/dismiss", {})
        except GuiError as exc:
            log_event("clear_dialogs_failed", error=str(exc), details=exc.details)
            raise
        self.focus(main)

    def _ocr_rect(self, rect: Geometry, psm: int = 11) -> list[Token]:
        try:
            from PIL import Image, ImageOps
        except ImportError as exc:
            raise GuiError("python3-pil is required for OCR") from exc
        self._seq += 1
        screen = TMP_DIR / f"screen-{self._seq}.png"
        cropped = TMP_DIR / f"crop-{self._seq}.png"
        self._run(["scrot", "-o", str(screen)], timeout=8.0)
        try:
            image = Image.open(screen)
            region = image.crop((rect.x, rect.y, rect.right, rect.bottom)).convert("L")
            region = ImageOps.autocontrast(region)
            region = region.resize(
                (int(region.width * OCR_SCALE), int(region.height * OCR_SCALE)),
                Image.LANCZOS,
            )
            region.save(cropped)
        finally:
            screen.unlink(missing_ok=True)
        try:
            out = self._run(
                ["tesseract", str(cropped), "stdout", "--psm", str(psm), "tsv"],
                timeout=20.0,
            )
        finally:
            cropped.unlink(missing_ok=True)
        return parse_tsv(out, rect, OCR_SCALE)

    def ocr_snapshot(self, wid: int, psm: int = 11) -> tuple[Geometry, list[Token]]:
        geom = self.geometry(wid)
        return geom, self._ocr_rect(geom, psm=psm)

    def ocr_region(
        self,
        wid: int,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        psm: int = 11,
    ) -> tuple[Geometry, list[Token]]:
        geom = self.geometry(wid)
        left = max(0, int(geom.width * x1))
        top = max(0, int(geom.height * y1))
        right = min(geom.width, int(geom.width * x2))
        bottom = min(geom.height, int(geom.height * y2))
        rect = Geometry(
            geom.x + left,
            geom.y + top,
            max(1, right - left),
            max(1, bottom - top),
        )
        return geom, self._ocr_rect(rect, psm=psm)

    def ocr_box_abs(
        self, x1: float, y1: float, x2: float, y2: float, psm: int = 11
    ) -> list[Token]:
        rect = Geometry(int(x1), int(y1), max(1, int(x2 - x1)), max(1, int(y2 - y1)))
        return self._ocr_rect(rect, psm=psm)

    def _remember_trade_row(self, geom: Geometry, token: Token) -> tuple[float, float]:
        self._trade_row = (
            (token.x - geom.x) / max(1, geom.width),
            (token.y - geom.y) / max(1, geom.height),
        )
        return token.x, token.y

    def locate_ticket(
        self, ticket: int, use_cache: bool = True
    ) -> tuple[int, float, float]:
        main = self.main_window()
        self.clear_dialogs(main)
        self.key("ctrl+F9")
        time.sleep(0.08)
        geom = self.geometry(main)
        if use_cache and self._trade_row is not None:
            return (
                main,
                geom.x + self._trade_row[0] * geom.width,
                geom.y + self._trade_row[1] * geom.height,
            )
        last: GuiError | None = None
        attempts = (
            ((0.0, 0.54, 0.55, 1.0), 6),
            ((0.0, 0.54, 1.0, 1.0), 6),
            ((0.0, 0.30, 1.0, 1.0), 11),
            (None, 11),
        )
        for region, psm in attempts:
            if region is None:
                _, tokens = self.ocr_snapshot(main, psm=psm)
            else:
                _, tokens = self.ocr_region(main, *region, psm=psm)
            try:
                token = find_ticket(tokens, ticket)
                x, y = self._remember_trade_row(geom, token)
                return main, x, y
            except GuiError as exc:
                last = exc
        raise GuiError(f"could not locate ticket {ticket} in Trade tab: {last}")

    def _open_position_dialog(self, ticket: int, menu_word: str) -> int:
        last_error: GuiError | None = None
        for attempt in range(2):
            use_cache = attempt == 0 and self._trade_row is not None
            try:
                main, row_x, row_y = self.locate_ticket(ticket, use_cache=use_cache)
            except GuiError:
                self._trade_row = None
                main, row_x, row_y = self.locate_ticket(ticket, use_cache=False)
            self.click(row_x, row_y, button=3)
            time.sleep(0.06)
            target = None
            if use_cache and menu_word in self._menu_offsets:
                dx, dy = self._menu_offsets[menu_word]
                target = (row_x + dx, row_y + dy)
            else:
                boxes = (
                    (row_x - 40.0, row_y - 170.0, row_x + 280.0, row_y - 5.0),
                    (row_x - 120.0, row_y - 300.0, row_x + 420.0, row_y + 60.0),
                )
                for box in boxes:
                    for psm in (11, 6):
                        tokens = self.ocr_box_abs(*box, psm=psm)
                        matches = [
                            token
                            for token in tokens
                            if norm(token.text) == menu_word
                            and abs(token.x - row_x) <= 400.0
                            and row_y - 400.0 <= token.y <= row_y + 80.0
                        ]
                        if matches:
                            best = min(
                                matches,
                                key=lambda token: (
                                    abs(token.x - row_x) + abs(token.y - row_y)
                                ),
                            )
                            self._menu_offsets[menu_word] = (
                                best.x - row_x,
                                best.y - row_y,
                            )
                            target = (best.x, best.y)
                            break
                    if target is not None:
                        break
            if target is None:
                self._dismiss_safely()
                last_error = GuiError(f"context menu item {menu_word!r} not found")
                self._trade_row = None
                continue
            self.click(target[0], target[1])
            try:
                dialog = self.wait_new_dialog(main)
            except GuiError as exc:
                self._dismiss_safely()
                last_error = exc
                self._trade_row = None
                self._menu_offsets.pop(menu_word, None)
                continue
            try:
                title = self.window_name(dialog)
            except GuiError:
                title = ""
            if title_has_ticket(title, ticket):
                return dialog
            self._dismiss_safely()
            last_error = GuiError(
                f"dialog opened for wrong row: {title!r} (wanted #{ticket})"
            )
            self._trade_row = None
            self._menu_offsets.pop(menu_word, None)
        raise last_error or GuiError("could not open position dialog")

    def order(self, body: dict) -> dict:
        started = time.monotonic()
        symbol = str(body["symbol"]).strip()
        if not symbol or '"' in symbol or "\n" in symbol:
            raise ValueError("invalid symbol")
        side = str(body["side"]).strip().lower()
        if side not in ("buy", "sell"):
            raise ValueError(f"invalid side {side!r}")
        _positive_decimal(body["volume"], "volume")
        _nonnegative_decimal(body["sl"], "sl")
        _nonnegative_decimal(body["tp"], "tp")
        _check_deadline("order")
        payload: dict[str, object] = {
            "symbol": symbol,
            "side": side,
            "volume": str(body["volume"]),
            "sl": str(body["sl"]),
            "tp": str(body["tp"]),
        }
        for key in (
            "expected_volume",
            "expected_sl",
            "expected_tp",
            "digits",
            "volume_step",
        ):
            if key in body:
                payload[key] = body[key]
        result = win_gui_call("/order", payload)
        return {
            "ok": True,
            "latency_ms": round((time.monotonic() - started) * 1000.0, 1),
            "win_ms": result.get("latency_ms"),
        }

    def modify(self, body: dict) -> dict:
        started = time.monotonic()
        ticket = int(body["ticket"])
        if ticket <= 0:
            raise ValueError("ticket must be > 0")
        _nonnegative_decimal(body["sl"], "sl")
        _nonnegative_decimal(body["tp"], "tp")
        current_sl = _nonnegative_decimal(body["current_sl"], "current_sl")
        current_tp = _nonnegative_decimal(body["current_tp"], "current_tp")
        current_sl_text = str(body.get("current_sl_text", current_sl))
        current_tp_text = str(body.get("current_tp_text", current_tp))
        _check_deadline("modify before dialog")
        dialog = self._open_position_dialog(ticket, "modify")
        try:
            geometry = self.geometry(dialog)
            if geometry.width < 300 or geometry.height < 250:
                raise GuiError("position dialog geometry is invalid")
            _check_deadline("modify before submit")
            payload: dict[str, object] = {
                "ticket": ticket,
                "sl": str(body["sl"]),
                "tp": str(body["tp"]),
                "current_sl": float(current_sl),
                "current_tp": float(current_tp),
                "current_sl_text": current_sl_text,
                "current_tp_text": current_tp_text,
            }
            for key in ("digits", "volume_step"):
                if key in body:
                    payload[key] = body[key]
            result = win_gui_call("/modify_position", payload)
            return {
                "ok": True,
                "latency_ms": round((time.monotonic() - started) * 1000.0, 1),
                "win_ms": result.get("latency_ms"),
            }
        finally:
            self._dismiss_safely()

    def close(self, body: dict) -> dict:
        started = time.monotonic()
        ticket = int(body["ticket"])
        if ticket <= 0:
            raise ValueError("ticket must be > 0")
        volume = _positive_decimal(body["volume"], "volume")
        expected_volume = (
            _positive_decimal(body["expected_volume"], "expected_volume")
            if "expected_volume" in body
            else volume
        )
        _check_deadline("close before dialog")
        dialog = self._open_position_dialog(ticket, "close")
        try:
            geometry = self.geometry(dialog)
            if geometry.width < 300 or geometry.height < 250:
                raise GuiError("position dialog geometry is invalid")
            _check_deadline("close before submit")
            payload: dict[str, object] = {
                "ticket": ticket,
                "volume": str(body["volume"]),
            }
            if "expected_volume" in body:
                payload["expected_volume"] = str(expected_volume)
            if "volume_step" in body:
                payload["volume_step"] = body["volume_step"]
            result = win_gui_call("/close_position", payload)
            return {
                "ok": True,
                "latency_ms": round((time.monotonic() - started) * 1000.0, 1),
                "win_ms": result.get("latency_ms"),
            }
        finally:
            self._dismiss_safely()

    def warmup(self, body: dict) -> dict:
        symbol = str(body.get("symbol", "")).strip()
        if not symbol:
            raise GuiError(
                "warmup requires symbol",
                status=400,
                code="validation_error",
            )
        _check_deadline("warmup")
        result = win_gui_call("/warmup", {"symbol": symbol})
        return {"ok": True, "latency_ms": result.get("latency_ms")}

    @staticmethod
    def _dismiss_safely() -> None:
        try:
            win_gui_call("/dismiss", {})
        except (GuiError, OSError) as exc:
            log_event(
                "dismiss_failed",
                error=str(exc),
                details=getattr(exc, "details", None),
            )


DRIVER = GuiDriver()


def health_check() -> dict:
    DRIVER._xdo("getdisplaygeometry")
    win_gui_call("/healthz", timeout=min(3.0, WIN_GUI_TIMEOUT))
    return {"ok": True, "status": "ok", "service": "mt5-gui-agent"}


def dry_run() -> dict:
    checks: list[dict] = []
    display = os.environ.get("DISPLAY", "").strip()
    xdotool_path = shutil.which("xdotool")
    if not display:
        checks.append(
            {
                "name": "x11_automation",
                "ok": False,
                "status": "fail",
                "detail": "DISPLAY is not set",
            }
        )
    elif not xdotool_path:
        checks.append(
            {
                "name": "x11_automation",
                "ok": False,
                "status": "fail",
                "detail": f"xdotool not found in PATH (DISPLAY={display})",
            }
        )
    else:
        try:
            geometry = DRIVER._xdo("getdisplaygeometry")
            checks.append(
                {
                    "name": "x11_automation",
                    "ok": True,
                    "status": "pass",
                    "detail": f"DISPLAY={display}; xdotool={xdotool_path}; geometry={geometry}",
                }
            )
        except GuiError as exc:
            checks.append(
                {
                    "name": "x11_automation",
                    "ok": False,
                    "status": "fail",
                    "detail": f"DISPLAY={display}; {exc}",
                }
            )

    try:
        ready = win_gui_call("/healthz", timeout=min(3.0, WIN_GUI_TIMEOUT))
        checks.append(
            {
                "name": "win_gui_ready",
                "ok": True,
                "status": "pass",
                "detail": (
                    f"win-gui ready; main={ready.get('main')} "
                    f"foreground={ready.get('foreground')}"
                ),
            }
        )
    except GuiError as exc:
        checks.append(
            {
                "name": "win_gui_ready",
                "ok": False,
                "status": "fail",
                "detail": str(exc),
            }
        )

    ok = all(check["ok"] for check in checks)
    error = (
        ""
        if ok
        else "; ".join(
            f"{check['name']}: {check['detail']}" for check in checks if not check["ok"]
        )
    )
    return {"ok": ok, "mode": "HERETIC", "checks": checks, "error": error}


class Handler(BaseHTTPRequestHandler):
    server_version = "hermes-quant-gui-agent/0.3.0"

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            return

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length < 0 or length > 1024 * 1024:
            raise ValueError("invalid request body length")
        payload = json.loads(self.rfile.read(length) or b"{}")
        if not isinstance(payload, dict):
            raise TypeError("request body must be a JSON object")
        return payload

    def _deadline_header(self) -> int | None:
        raw = self.headers.get("X-Deadline-Ms")
        if raw is None or not str(raw).strip():
            return None
        try:
            return int(str(raw).strip())
        except ValueError as exc:
            raise ValueError(f"invalid X-Deadline-Ms {raw!r}") from exc

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            try:
                self._json(200, health_check())
            except GuiError as exc:
                log_event(
                    "health_failed",
                    error=str(exc),
                    code=exc.code,
                    details=exc.details,
                )
                self._json(503, exc.as_dict())
            except (OSError, RuntimeError, ValueError) as exc:
                log_event("health_failed", error=str(exc))
                self._json(503, {"ok": False, "error": str(exc)})
            return
        if path == "/status":
            try:
                out = win_gui_call("/status")
                self._json(200, out)
            except GuiError as exc:
                log_event("status_failed", error=str(exc), code=exc.code)
                self._json(503, exc.as_dict())
            return
        if path == "/dry-run":
            out = dry_run()
            if not out["ok"]:
                log_event("dry_run_failed", error=out["error"])
            self._json(200, out)
            return
        self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        routes = {
            "/order": DRIVER.order,
            "/modify": DRIVER.modify,
            "/close": DRIVER.close,
            "/warmup": DRIVER.warmup,
            "/dismiss": lambda _body: (win_gui_call("/dismiss", {}), {"ok": True})[1],
        }
        handler = routes.get(path)
        if handler is None:
            self._json(404, {"ok": False, "error": "not found"})
            return
        deadline_token = None
        operation_token = None
        acquired = False
        try:
            deadline = self._deadline_header()
            operation_id = self.headers.get("X-Operation-Id") or uuid.uuid4().hex
            deadline_token = _REQUEST_DEADLINE_MS.set(deadline)
            operation_token = _REQUEST_OPERATION_ID.set(operation_id)
            body = self._body()
            if path == "/dismiss":
                acquired = GUI_LOCK.acquire(timeout=2.0)
            else:
                remaining = _remaining_before_deadline()
                if remaining is not None and remaining <= 0:
                    raise GuiError(
                        "deadline expired before gui lock",
                        status=408,
                        code="deadline_expired",
                    )
                wait = (
                    max(0.01, min(GUI_LOCK_WAIT, remaining))
                    if remaining is not None
                    else GUI_LOCK_WAIT
                )
                acquired = GUI_LOCK.acquire(timeout=wait)
            if not acquired:
                raise GuiError(
                    f"gui agent busy for {GUI_LOCK_WAIT:.1f}s",
                    status=503,
                    code="gui_busy",
                )
            result = handler(body)
            self._json(200, result)
        except GuiError as exc:
            status = _gui_error_status(exc)
            log_event(
                "request_failed",
                path=path,
                status=status,
                error=str(exc),
                code=exc.code,
                submitted=exc.submitted,
                rejected=exc.rejected,
                details=exc.details,
            )
            self._json(status, exc.as_dict())
        except (ValueError, KeyError, TypeError) as exc:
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
        except (OSError, RuntimeError) as exc:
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
        finally:
            if acquired:
                GUI_LOCK.release()
            if deadline_token is not None:
                _REQUEST_DEADLINE_MS.reset(deadline_token)
            if operation_token is not None:
                _REQUEST_OPERATION_ID.reset(operation_token)

    def log_message(self, fmt: str, *args: object) -> None:
        print(f"gui-agent: {fmt % args}", file=sys.stderr, flush=True)


def main() -> int:
    print(f"mt5-gui-agent listening on :{PORT} display={DISPLAY}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
