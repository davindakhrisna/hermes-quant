"""HTTP GUI automation agent for MetaTrader 5 (HERETIC order transport).

Runs on Linux inside the mt5 container. Order placement and Position dialog
actions are delegated to the Win32 helper (win_gui.py) running in the same
container under Wine; this agent only locates the Trade tab row with OCR and
opens the context-menu dialog for close/modify.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DISPLAY = os.environ.get("DISPLAY", ":0")
HOST = os.environ.get("MT5_GUI_AGENT_HOST", "0.0.0.0")
PORT = int(os.environ.get("MT5_GUI_AGENT_PORT", "8091"))
WINDOW_NAME = os.environ.get("MT5_GUI_WINDOW_NAME", "MetaTrader")
WIN_GUI_URL = os.environ.get("WIN_GUI_URL", "http://127.0.0.1:8092").rstrip("/")
WIN_GUI_TIMEOUT = float(os.environ.get("WIN_GUI_TIMEOUT", "20"))

OCR_SCALE = 2.0
GUI_LOCK = threading.Lock()
TMP_DIR = Path("/tmp/hermes-quant-gui")


class GuiError(RuntimeError):
    pass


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


def win_gui_call(path: str, payload: dict | None = None) -> dict:
    url = f"{WIN_GUI_URL}{path}"
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        url,
        data=data,
        method="GET" if payload is None else "POST",
        headers={"Content-Type": "application/json"} if data is not None else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=WIN_GUI_TIMEOUT) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace").strip()
        raise GuiError(f"win-gui {path}: HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise GuiError(f"win-gui {path}: {exc}") from exc
    try:
        out = json.loads(body or b"{}")
    except json.JSONDecodeError as exc:
        raise GuiError(f"win-gui {path}: invalid JSON response") from exc
    if out.get("ok") is not True:
        raise GuiError(f"win-gui {path}: {out.get('error', 'request failed')}")
    return out


class GuiDriver:
    def __init__(self) -> None:
        TMP_DIR.mkdir(parents=True, exist_ok=True)
        self.env = {**os.environ, "DISPLAY": DISPLAY}
        self._main_id = 0
        self._seq = 0
        self._trade_row: tuple[float, float] | None = None
        self._menu_offsets: dict[str, tuple[float, float]] = {}

    # --- process / X11 primitives -------------------------------------------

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
        win_gui_call("/dismiss", {})
        self.focus(main)

    # --- OCR -----------------------------------------------------------------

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

    # --- position row -------------------------------------------------------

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
            if f"#{ticket}" in title:
                return dialog
            self._dismiss_safely()
            last_error = GuiError(
                f"dialog opened for wrong row: {title!r} (wanted #{ticket})"
            )
            self._trade_row = None
            self._menu_offsets.pop(menu_word, None)
        raise last_error or GuiError("could not open position dialog")

    # --- public operations --------------------------------------------------

    def order(self, body: dict) -> dict:
        started = time.monotonic()
        result = win_gui_call(
            "/order",
            {
                "symbol": str(body["symbol"]),
                "side": str(body["side"]),
                "volume": str(body["volume"]),
                "sl": str(body["sl"]),
                "tp": str(body["tp"]),
            },
        )
        return {
            "ok": True,
            "latency_ms": round((time.monotonic() - started) * 1000.0, 1),
            "win_ms": result.get("latency_ms"),
        }

    def modify(self, body: dict) -> dict:
        started = time.monotonic()
        ticket = int(body["ticket"])
        dialog = self._open_position_dialog(ticket, "modify")
        try:
            geometry = self.geometry(dialog)
            if geometry.width < 300 or geometry.height < 250:
                raise GuiError("position dialog geometry is invalid")
            result = win_gui_call(
                "/modify_position",
                {
                    "ticket": ticket,
                    "sl": str(body["sl"]),
                    "tp": str(body["tp"]),
                    "current_sl": float(body["current_sl"]),
                    "current_tp": float(body["current_tp"]),
                    "current_sl_text": str(body.get("current_sl_text", "")),
                    "current_tp_text": str(body.get("current_tp_text", "")),
                },
            )
            return {
                "ok": True,
                "latency_ms": round((time.monotonic() - started) * 1000.0, 1),
                "win_ms": result.get("latency_ms"),
            }
        except GuiError:
            self._dismiss_safely()
            raise

    def close(self, body: dict) -> dict:
        started = time.monotonic()
        ticket = int(body["ticket"])
        dialog = self._open_position_dialog(ticket, "close")
        try:
            geometry = self.geometry(dialog)
            if geometry.width < 300 or geometry.height < 250:
                raise GuiError("position dialog geometry is invalid")
            result = win_gui_call(
                "/close_position",
                {
                    "ticket": ticket,
                    "volume": str(body["volume"]),
                },
            )
            return {
                "ok": True,
                "latency_ms": round((time.monotonic() - started) * 1000.0, 1),
                "win_ms": result.get("latency_ms"),
            }
        except GuiError:
            self._dismiss_safely()
            raise

    def warmup(self, body: dict) -> dict:
        symbol = str(body.get("symbol", "")).strip()
        if not symbol:
            raise GuiError("warmup requires symbol")
        result = win_gui_call("/warmup", {"symbol": symbol})
        return {"ok": True, "latency_ms": result.get("latency_ms")}

    @staticmethod
    def _dismiss_safely() -> None:
        try:
            win_gui_call("/dismiss", {})
        except GuiError:
            pass


DRIVER = GuiDriver()


class Handler(BaseHTTPRequestHandler):
    server_version = "hermes-quant-gui-agent/0.2.0"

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
        return json.loads(self.rfile.read(length) or b"{}")

    def do_GET(self) -> None:
        if self.path != "/healthz":
            self._json(404, {"ok": False, "error": "not found"})
            return
        try:
            DRIVER._xdo("getdisplaygeometry")
            win_gui_call("/healthz")
            self._json(200, {"ok": True, "status": "ok", "service": "mt5-gui-agent"})
        except GuiError as exc:
            self._json(503, {"ok": False, "error": str(exc)})

    def do_POST(self) -> None:
        routes = {
            "/order": DRIVER.order,
            "/modify": DRIVER.modify,
            "/close": DRIVER.close,
            "/warmup": DRIVER.warmup,
            "/dismiss": lambda _body: (
                win_gui_call("/dismiss", {}),
                {"ok": True},
            )[1],
        }
        handler = routes.get(self.path)
        if handler is None:
            self._json(404, {"error": "not found"})
            return
        try:
            body = self._body()
            with GUI_LOCK:
                result = handler(body)
            self._json(200, result)
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            self._json(400, {"ok": False, "error": str(exc)})
        except (GuiError, OSError) as exc:
            self._json(503, {"ok": False, "error": str(exc)})

    def log_message(self, *args: object) -> None:
        return


def main() -> int:
    print(f"mt5-gui-agent listening on :{PORT} display={DISPLAY}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
