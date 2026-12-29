"""HTTP bridge between the Go control plane and the MT5 RPyC server.

Only this process speaks RPyC. Core calls it over the compose network, so the
MT5 client stays in one place and the Go side has a typed JSON contract.
"""

from __future__ import annotations

import contextvars
import json
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mt5linux import MetaTrader5

MT5_HOST = os.environ.get("MT5_HOST", "mt5")
MT5_PORT = int(os.environ.get("MT5_PORT", "8001"))
BROKER_TZ_OFFSET_SECONDS = int(os.environ.get("BROKER_TZ_OFFSET_SECONDS", "0"))
BROKER_TZ_DST_ZONE = os.environ.get("BROKER_TZ_DST_ZONE", "").strip()


def _parse_broker_zone(name: str) -> ZoneInfo | None:
    name = name.strip()
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"unknown broker DST zone {name!r}") from exc


_BROKER_DST_ZONE: ZoneInfo | None = _parse_broker_zone(BROKER_TZ_DST_ZONE)
TRADING_MODE = os.environ.get("TRADING_MODE", "NORMAL").strip().upper()
if TRADING_MODE not in ("NORMAL", "HERETIC"):
    raise RuntimeError(f"bridge: invalid TRADING_MODE {TRADING_MODE!r}")
GUI_AGENT_URL = os.environ.get("GUI_AGENT_URL", "http://mt5:8091").rstrip("/")
CORE_BROKER_TIMEOUT = float(os.environ.get("CORE_BROKER_TIMEOUT", "30"))
GUI_TIMEOUT = float(os.environ.get("GUI_TIMEOUT", "15"))
GUI_CONFIRM_TIMEOUT = float(os.environ.get("GUI_CONFIRM_TIMEOUT", "12"))
GUI_POLL_INTERVAL = float(os.environ.get("GUI_POLL_INTERVAL", "0.05"))
GUI_LOCK_WAIT = float(os.environ.get("GUI_LOCK_WAIT", "2"))
GUI_FOCUS_SAFETY_MARGIN = float(os.environ.get("GUI_FOCUS_SAFETY_MARGIN", "0.25"))
HEALTHZ_LOCK_TIMEOUT = float(os.environ.get("HEALTHZ_LOCK_TIMEOUT", "1"))
HEALTHZ_GUI_TIMEOUT = float(os.environ.get("HEALTHZ_GUI_TIMEOUT", "1.5"))
_RPYC_LOCK = threading.RLock()
_GUI_LOCK = threading.RLock()
_HOST_LOCKS_GUARD = threading.Lock()
_HOST_RPYC_LOCKS: dict[tuple[str, int], threading.RLock] = {}
_HOST_GUI_LOCKS: dict[tuple[str, int], threading.RLock] = {}
MT5_HOST_HEADER = "X-MT5-Host"
MT5_PORT_HEADER = "X-MT5-Port"
MT5_GUI_PORT_HEADER = "X-MT5-GUI-Port"
_MT5_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
DEADLINE_HEADER = "X-Deadline-Ms"
OPERATION_ID_HEADER = "X-Operation-Id"
DONE_RETCODE = 10009
DRY_RUN_OK_RETCODES = (0, DONE_RETCODE)
DRY_RUN_MARKET_CLOSED = 10018
DRY_RUN_TRADE_DISABLED = 10017
DRY_RUN_SERVER_DISABLES_AT = 10026
DRY_RUN_CLIENT_DISABLES_AT = 10027
FILLED_RETCODES = (DONE_RETCODE,)
PENDING_RETCODES = (10008, 10010)
DEFINITE_REJECT_RETCODES = frozenset(
    {
        10004,
        10006,
        10007,
        10013,
        10014,
        10015,
        10016,
        10017,
        10018,
        10019,
        10020,
        10021,
        10022,
        10023,
        10024,
        10025,
        10026,
        10027,
        10028,
        10029,
        10030,
        10032,
        10033,
        10034,
        10035,
        10036,
        10038,
        10039,
        10040,
        10041,
        10042,
        10043,
        10044,
        10045,
        10046,
    }
)
EXIT_DEAL_ENTRIES = (1, 2, 3)
MUTATION_PATHS = ("/order", "/close", "/modify")

_CALL_DEADLINE_MS: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "bridge_call_deadline_ms", default=None
)
_CALL_OPERATION_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "bridge_call_operation_id", default=None
)
_REQUEST_DEADLINE_MS: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "bridge_request_deadline_ms", default=None
)
_REQUEST_OPERATION_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "bridge_request_operation_id", default=None
)
_REQUEST_MT5_TARGET: contextvars.ContextVar[tuple[str, int, str] | None] = (
    contextvars.ContextVar("bridge_request_mt5_target", default=None)
)


def _default_gui_port() -> int:
    parsed = urlparse(GUI_AGENT_URL)
    return parsed.port or 8091


def _current_mt5_target() -> tuple[str, int, str]:
    target = _REQUEST_MT5_TARGET.get()
    if target is not None:
        return target
    return MT5_HOST, MT5_PORT, GUI_AGENT_URL


def _rpyc_lock() -> threading.RLock:
    host, port, _ = _current_mt5_target()
    if host == MT5_HOST and port == MT5_PORT:
        return _RPYC_LOCK
    key = (host, port)
    with _HOST_LOCKS_GUARD:
        lock = _HOST_RPYC_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _HOST_RPYC_LOCKS[key] = lock
        return lock


def _gui_lock() -> threading.RLock:
    host, port, _ = _current_mt5_target()
    if host == MT5_HOST and port == MT5_PORT:
        return _GUI_LOCK
    key = (host, port)
    with _HOST_LOCKS_GUARD:
        lock = _HOST_GUI_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _HOST_GUI_LOCKS[key] = lock
        return lock


def _request_mt5_target(headers) -> tuple[str, int, str] | None:
    raw_host = (headers.get(MT5_HOST_HEADER) or "").strip()
    raw_port = (headers.get(MT5_PORT_HEADER) or "").strip()
    raw_gui_port = (headers.get(MT5_GUI_PORT_HEADER) or "").strip()
    if not raw_host and not raw_port and not raw_gui_port:
        return None
    host = raw_host or MT5_HOST
    if not _MT5_HOST_RE.fullmatch(host) or ".." in host:
        raise ValueError(f"invalid {MT5_HOST_HEADER}: {host!r}")
    port = MT5_PORT
    if raw_port:
        try:
            port = int(raw_port)
        except ValueError as exc:
            raise ValueError(f"invalid {MT5_PORT_HEADER}: {raw_port!r}") from exc
        if port < 1 or port > 65535:
            raise ValueError(f"{MT5_PORT_HEADER} out of range: {port}")
    gui_port = _default_gui_port()
    if raw_gui_port:
        try:
            gui_port = int(raw_gui_port)
        except ValueError as exc:
            raise ValueError(
                f"invalid {MT5_GUI_PORT_HEADER}: {raw_gui_port!r}"
            ) from exc
        if gui_port < 1 or gui_port > 65535:
            raise ValueError(f"{MT5_GUI_PORT_HEADER} out of range: {gui_port}")
    if host == MT5_HOST and port == MT5_PORT and not raw_gui_port:
        gui_url = GUI_AGENT_URL
    else:
        gui_url = f"http://{host}:{gui_port}"
    return host, port, gui_url


TIMEFRAMES = {
    "M1": 1,
    "M5": 5,
    "M15": 15,
    "M30": 30,
    "H1": 16385,
    "H4": 16388,
    "D1": 16408,
}

ORDER_FILLING_FOK = 0
ORDER_FILLING_IOC = 1
ORDER_FILLING_RETURN = 2
SYMBOL_FILLING_FOK = 1
SYMBOL_FILLING_IOC = 2
TRADE_ACTION_DEAL = 1
TRADE_ACTION_SLTP = 6


def validate_timeouts() -> None:
    if GUI_TIMEOUT <= 0:
        raise RuntimeError(f"bridge: GUI_TIMEOUT must be > 0, got {GUI_TIMEOUT}")
    if GUI_CONFIRM_TIMEOUT <= 0:
        raise RuntimeError(
            f"bridge: GUI_CONFIRM_TIMEOUT must be > 0, got {GUI_CONFIRM_TIMEOUT}"
        )
    if GUI_TIMEOUT + GUI_CONFIRM_TIMEOUT >= CORE_BROKER_TIMEOUT:
        raise RuntimeError(
            "bridge: GUI_TIMEOUT + GUI_CONFIRM_TIMEOUT "
            f"({GUI_TIMEOUT + GUI_CONFIRM_TIMEOUT}s) must be strictly less than "
            f"CORE_BROKER_TIMEOUT ({CORE_BROKER_TIMEOUT}s)"
        )


def log_event(event: str, **fields: object) -> None:
    payload: dict[str, object] = {"ts": round(time.time(), 3), "event": event}
    payload.update(fields)
    print(json.dumps(payload, default=str), file=sys.stderr, flush=True)


class BridgeError(RuntimeError):
    http_status = 503
    code = "bridge_error"

    def __init__(
        self,
        message: str,
        *,
        retcode: int | None = None,
        comment: str = "",
        details: dict | None = None,
        submitted: bool = False,
        ambiguous: bool = False,
    ) -> None:
        super().__init__(message)
        self.retcode = retcode
        self.comment = comment
        self.details = details or {}
        self.submitted = submitted
        self.ambiguous = ambiguous
        self.code = type(self).code

    def as_dict(self) -> dict:
        out: dict[str, object] = {
            "error": str(self),
            "code": self.code,
            "submitted": self.submitted,
            "ambiguous": self.ambiguous,
        }
        if self.retcode is not None:
            out["retcode"] = self.retcode
        if self.comment:
            out["comment"] = self.comment
        if self.details:
            out["details"] = self.details
        return out


class DefiniteRejection(BridgeError):
    http_status = 400
    code = "rejected"

    def __init__(
        self,
        message: str,
        *,
        retcode: int | None = None,
        comment: str = "",
        details: dict | None = None,
    ) -> None:
        super().__init__(
            message,
            retcode=retcode,
            comment=comment,
            details=details,
            submitted=False,
            ambiguous=False,
        )


class BrokerRejected(DefiniteRejection):
    code = "broker_rejected"


class AmbiguousExecution(BridgeError):
    http_status = 503
    code = "ambiguous"

    def __init__(
        self,
        message: str,
        *,
        retcode: int | None = None,
        comment: str = "",
        details: dict | None = None,
    ) -> None:
        super().__init__(
            message,
            retcode=retcode,
            comment=comment,
            details=details,
            submitted=True,
            ambiguous=True,
        )


class TransientFailure(BridgeError):
    http_status = 503
    code = "transient_failure"


def connect() -> MetaTrader5:
    host, port, _ = _current_mt5_target()
    client = MetaTrader5(host=host, port=port)
    try:
        if not client.initialize():
            raise RuntimeError(f"initialize failed: {client.last_error()}")
    except BaseException:
        close_rpyc(client)
        raise
    return client


def account_payload(client: MetaTrader5) -> dict:
    info = client.account_info()
    if info is None:
        raise RuntimeError("account_info returned None (no login?)")
    return {
        "login": info.login,
        "server": info.server,
        "currency": info.currency,
        "balance": float(info.balance),
        "equity": float(info.equity),
        "margin": float(info.margin),
        "margin_free": float(info.margin_free),
        "leverage": info.leverage,
        "margin_mode": info.margin_mode,
    }


def close_rpyc(client: MetaTrader5) -> None:
    """Close only the RPyC transport socket; never call client.shutdown()."""
    conn = getattr(client, "_MetaTrader5__conn", None)
    if conn is not None and hasattr(conn, "close"):
        try:
            conn.close()
        except (OSError, EOFError, RuntimeError):
            pass


def _finite_decimal(value: object, label: str) -> Decimal:
    try:
        parsed = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError) as exc:
        raise ValueError(f"{label} must be a number") from exc
    if not parsed.is_finite():
        raise ValueError(f"{label} must be finite")
    return parsed


def _nonnegative_decimal(value: object, label: str) -> Decimal:
    parsed = _finite_decimal(value, label)
    if parsed < 0:
        raise ValueError(f"{label} must be >= 0")
    return parsed


def _round_price_info(info, value: object) -> float:
    parsed = _nonnegative_decimal(value, "price")
    if parsed == 0:
        return 0.0
    tick_size = float(getattr(info, "trade_tick_size", 0.0) or 0.0)
    digits = int(getattr(info, "digits", 5) or 0)
    price = float(parsed)
    snapped = round(price / tick_size) * tick_size if tick_size > 0 else price
    return round(snapped, digits)


def round_price(client: MetaTrader5, symbol: str, value: float) -> float:
    """Snap a price to the symbol's tick_size and digits (0.0 stays 0.0)."""
    parsed = _nonnegative_decimal(value, "price")
    if parsed == 0:
        return 0.0
    info = client.symbol_info(symbol)
    if info is None:
        return float(parsed)
    return _round_price_info(info, parsed)


def _zone_in_dst(zone: ZoneInfo, epoch: int) -> bool:
    dst = datetime.fromtimestamp(epoch, UTC).astimezone(zone).dst()
    return dst is not None and dst.total_seconds() > 0


def _clamp_gap_to_transition(zone: ZoneInfo, before_utc: int, after_utc: int) -> int:
    target = _zone_in_dst(zone, after_utc)
    low = before_utc
    high = after_utc
    while low + 1 < high:
        mid = (low + high) // 2
        if _zone_in_dst(zone, mid) == target:
            high = mid
        else:
            low = mid
    return high


def _to_utc_epoch(
    raw_ts: int,
    offset_seconds: int | None = None,
    dst_zone: ZoneInfo | None = None,
) -> int:
    """Convert a broker wall-clock timestamp encoded as naive UTC to UTC.

    The broker uses its standard offset east of UTC, plus one hour while the
    configured DST zone observes daylight saving. Ambiguous repeated fall-back
    times resolve to the earlier UTC instant (fold=0); nonexistent spring-forward
    gap times saturate to the transition instant so output stays monotonic.
    """
    ts = int(raw_ts)
    if ts <= 0:
        return 0
    if offset_seconds is None:
        offset_seconds = BROKER_TZ_OFFSET_SECONDS
        if dst_zone is None:
            dst_zone = _BROKER_DST_ZONE
    offset = int(offset_seconds)
    if dst_zone is None:
        return ts - offset
    standard_utc = ts - offset
    dst_utc = standard_utc - 3600
    candidates = []
    if _zone_in_dst(dst_zone, dst_utc):
        candidates.append(dst_utc)
    if not _zone_in_dst(dst_zone, standard_utc):
        candidates.append(standard_utc)
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) == 2:
        return min(candidates)
    return _clamp_gap_to_transition(dst_zone, dst_utc, standard_utc)


def _request_broker_time(headers) -> tuple[int, ZoneInfo | None]:
    raw_offset = headers.get("X-Broker-TZ-Offset-Seconds")
    if raw_offset is None:
        offset = BROKER_TZ_OFFSET_SECONDS
    else:
        try:
            offset = int(str(raw_offset).strip())
        except ValueError as exc:
            raise ValueError(f"invalid broker timezone offset {raw_offset!r}") from exc
        if offset < -12 * 3600 or offset > 14 * 3600 or offset % 60 != 0:
            raise ValueError(f"invalid broker timezone offset {raw_offset!r}")
    raw_zone = headers.get("X-Broker-TZ-DST-Zone")
    if raw_zone is None:
        zone = _BROKER_DST_ZONE
    else:
        zone = _parse_broker_zone(str(raw_zone))
    return offset, zone


def _request_trading_mode(headers) -> str:
    raw = headers.get("X-Trading-Mode")
    if raw is None or not str(raw).strip():
        return TRADING_MODE
    mode = str(raw).strip().upper()
    if mode not in ("NORMAL", "HERETIC"):
        raise ValueError(f"invalid trading mode {raw!r}")
    return mode


def resolve_filling_mode(client: MetaTrader5, symbol: str) -> int:
    info = client.symbol_info(symbol)
    mask = int(getattr(info, "filling_mode", 0) or 0) if info is not None else 0
    if mask & SYMBOL_FILLING_IOC:
        return ORDER_FILLING_IOC
    if mask & SYMBOL_FILLING_FOK:
        return ORDER_FILLING_FOK
    return ORDER_FILLING_RETURN


def bars_payload(
    client: MetaTrader5,
    symbol: str,
    timeframe: str,
    count: int,
    include_forming: bool = False,
    start_pos: int | None = None,
    tz_offset_seconds: int | None = None,
    dst_zone: ZoneInfo | None = None,
) -> list:
    tf = TIMEFRAMES.get(timeframe)
    if tf is None:
        raise ValueError(f"unsupported timeframe {timeframe!r}")
    if not client.symbol_select(symbol, True):
        raise ValueError(f"symbol {symbol!r} is not selectable")
    if start_pos is None:
        start_pos = 0 if include_forming else 1
    if start_pos < 0 or count <= 0:
        raise ValueError("start_pos must be >= 0 and count must be > 0")
    rates = client.copy_rates_from_pos(symbol, tf, start_pos, count)
    if rates is None:
        raise RuntimeError(f"copy_rates_from_pos failed: {client.last_error()}")
    return [
        {
            "ts": _to_utc_epoch(int(r["time"]), tz_offset_seconds, dst_zone),
            "open": float(r["open"]),
            "high": float(r["high"]),
            "low": float(r["low"]),
            "close": float(r["close"]),
            "volume": int(r["tick_volume"]),
        }
        for r in rates
    ]


def positions_payload(client: MetaTrader5) -> list:
    rows = client.positions_get()
    if rows is None:
        raise RuntimeError(f"positions_get returned None: {client.last_error()}")
    return [
        {
            "ticket": int(p.ticket),
            "symbol": p.symbol,
            "type": int(p.type),
            "volume": float(p.volume),
            "price_open": float(p.price_open),
            "price_current": float(p.price_current),
            "sl": float(getattr(p, "sl", 0.0) or 0.0),
            "tp": float(getattr(p, "tp", 0.0) or 0.0),
            "profit": float(p.profit),
            "magic": int(p.magic),
            "comment": p.comment,
        }
        for p in rows
    ]


def tick_payload(
    client: MetaTrader5,
    name: str,
    tz_offset_seconds: int | None = None,
    dst_zone: ZoneInfo | None = None,
) -> dict:
    if not client.symbol_select(name, True):
        raise ValueError(f"symbol {name!r} is not selectable")
    tick = client.symbol_info_tick(name)
    if tick is None:
        raise ValueError(f"no tick for {name!r}")
    return {
        "symbol": name,
        "bid": float(tick.bid),
        "ask": float(tick.ask),
        "time": _to_utc_epoch(int(tick.time), tz_offset_seconds, dst_zone),
    }


def broker_clock_payload(client: MetaTrader5, name: str) -> dict:
    if not client.symbol_select(name, True):
        raise ValueError(f"symbol {name!r} is not selectable")
    tick = client.symbol_info_tick(name)
    if tick is None:
        raise ValueError(f"no tick for {name!r}")
    return {"symbol": name, "server_time": int(tick.time)}


def symbols_payload(client: MetaTrader5) -> list[dict]:
    infos = client.symbols_get()
    if infos is None:
        raise RuntimeError("symbols_get returned None")
    out = [
        {
            "name": str(info.name),
            "description": str(getattr(info, "description", "") or ""),
        }
        for info in infos
    ]
    out.sort(key=lambda item: item["name"])
    return out


def _verified_symbol_metrics(
    client: MetaTrader5, name: str, info
) -> tuple[float, float]:
    reported_tv = float(info.trade_tick_value)
    tick_size = float(info.trade_tick_size)
    tick_value = reported_tv
    margin_per_lot = 0.0
    base_price = 0.0
    try:
        tick = client.symbol_info_tick(name)
    except (OSError, ValueError, TypeError, AttributeError):
        tick = None
    if tick is not None:
        ask = float(getattr(tick, "ask", 0.0) or 0.0)
        bid = float(getattr(tick, "bid", 0.0) or 0.0)
        base_price = ask if ask > 0 else bid
    if base_price <= 0:
        ask = float(getattr(info, "ask", 0.0) or 0.0)
        bid = float(getattr(info, "bid", 0.0) or 0.0)
        base_price = ask if ask > 0 else bid

    calc_profit = getattr(client, "order_calc_profit", None)
    if (
        callable(calc_profit)
        and tick_size > 0
        and math.isfinite(tick_size)
        and base_price > 0
        and math.isfinite(base_price)
    ):
        steps = 1000.0
        delta = tick_size * steps
        profit = None
        for side, close_price in ((0, base_price + delta), (1, base_price - delta)):
            if close_price <= 0:
                continue
            try:
                raw_profit = calc_profit(side, name, 1.0, base_price, close_price)
            except (OSError, ValueError, TypeError):
                raw_profit = None
            if (
                raw_profit is not None
                and math.isfinite(float(raw_profit))
                and float(raw_profit) > 0
            ):
                profit = float(raw_profit)
                break
        if profit is not None:
            calc_tv = profit / steps
            if (
                reported_tv <= 0
                or abs(calc_tv - reported_tv) / max(reported_tv, calc_tv) > 0.01
            ):
                print(
                    f"bridge: tick_value mismatch for {name}: "
                    f"reported={reported_tv} calc={calc_tv}; using calc",
                    file=sys.stderr,
                    flush=True,
                )
            tick_value = calc_tv

    calc_margin = getattr(client, "order_calc_margin", None)
    if callable(calc_margin) and base_price > 0 and math.isfinite(base_price):
        try:
            raw_margin = calc_margin(0, name, 1.0, base_price)
        except (OSError, ValueError, TypeError):
            raw_margin = None
        if (
            raw_margin is not None
            and math.isfinite(float(raw_margin))
            and float(raw_margin) > 0
        ):
            margin_per_lot = float(raw_margin)

    return tick_value, margin_per_lot


def symbol_payload(client: MetaTrader5, name: str) -> dict:
    if not client.symbol_select(name, True):
        raise ValueError(f"symbol {name!r} is not selectable")
    info = client.symbol_info(name)
    if info is None:
        raise ValueError(f"symbol {name!r} not found")
    tick_value, margin_per_lot = _verified_symbol_metrics(client, name, info)
    out = {
        "name": info.name,
        "description": info.description,
        "contract_size": float(info.trade_contract_size),
        "tick_size": float(info.trade_tick_size),
        "tick_value": tick_value,
        "volume_min": float(info.volume_min),
        "volume_max": float(info.volume_max),
        "volume_step": float(info.volume_step),
        "digits": int(info.digits),
        "filling_mode": int(getattr(info, "filling_mode", 0) or 0),
        "swap_long": float(getattr(info, "swap_long", 0.0) or 0.0),
        "swap_short": float(getattr(info, "swap_short", 0.0) or 0.0),
    }
    if margin_per_lot > 0:
        out["margin_per_lot"] = margin_per_lot
    return out


def deals_payload(
    client: MetaTrader5,
    days: int,
    tz_offset_seconds: int | None = None,
    dst_zone: ZoneInfo | None = None,
) -> list:
    # mt5linux cannot pickle datetime arguments: serialize ISO strings and let
    # the remote interpreter construct them, which also avoids its missing
    # datetime import in the eval namespace. Add +1 day to the upper bound so
    # MT5 servers running ahead of UTC (e.g. GMT+2/+3) never drop recent deals.
    now_utc = datetime.now(UTC).replace(tzinfo=None)
    end = now_utc + timedelta(days=1)
    start = now_utc - timedelta(days=max(1, days))
    code = (
        "mt5.history_deals_get("
        f"__import__('datetime').datetime.fromisoformat({start.isoformat()!r}), "
        f"__import__('datetime').datetime.fromisoformat({end.isoformat()!r}))"
    )
    connection = client._MetaTrader5__conn
    rows = connection.eval(code)
    if rows is None:
        raise RuntimeError(f"history_deals_get returned None: {client.last_error()}")
    return [
        {
            "ticket": int(d.ticket),
            "order": int(d.order),
            "symbol": d.symbol,
            "type": int(d.type),
            "entry": int(d.entry),
            "volume": float(d.volume),
            "price": float(d.price),
            "profit": float(d.profit),
            "commission": float(d.commission),
            "swap": float(d.swap),
            "position": int(d.position_id),
            "time": _to_utc_epoch(int(d.time), tz_offset_seconds, dst_zone),
            "magic": int(d.magic),
            "comment": d.comment,
        }
        for d in rows
    ]


def _symbol_info(client: MetaTrader5, symbol: str):
    info = client.symbol_info(symbol)
    if info is None:
        raise ValueError(f"symbol {symbol!r} not found")
    return info


def _decimal_places(step: object) -> int:
    step_dec = _finite_decimal(step, "volume_step")
    if step_dec <= 0:
        return 8
    exponent = step_dec.normalize().as_tuple().exponent
    if not isinstance(exponent, int):
        return 8
    return max(0, -exponent)


def _format_volume(volume: object, step: object) -> str:
    volume_dec = _finite_decimal(volume, "volume")
    step_dec = _finite_decimal(step, "volume_step")
    if step_dec > 0:
        units = volume_dec / step_dec
        if units != units.to_integral_value():
            raise ValueError(
                f"volume {volume_dec} is not a multiple of volume_step {step_dec}"
            )
    places = _decimal_places(step_dec)
    return format(volume_dec, f".{places}f")


def _validate_volume(volume: object, info) -> Decimal:
    volume_dec = _finite_decimal(volume, "volume")
    if volume_dec <= 0:
        raise ValueError("volume must be > 0")
    min_volume = _finite_decimal(getattr(info, "volume_min", 0) or 0, "volume_min")
    max_volume = _finite_decimal(getattr(info, "volume_max", 0) or 0, "volume_max")
    step = _finite_decimal(getattr(info, "volume_step", 0) or 0, "volume_step")
    if min_volume > 0 and volume_dec < min_volume:
        raise ValueError(f"volume {volume_dec} below volume_min {min_volume}")
    if max_volume > 0 and volume_dec > max_volume:
        raise ValueError(f"volume {volume_dec} above volume_max {max_volume}")
    if step > 0:
        units = volume_dec / step
        if units != units.to_integral_value():
            raise ValueError(
                f"volume {volume_dec} is not a multiple of volume_step {step}"
            )
    return volume_dec


def _volume_tolerance(step: object) -> Decimal:
    step_dec = _finite_decimal(step, "volume_step")
    if step_dec <= 0:
        return Decimal("1e-9")
    return step_dec / Decimal(1000)


def _volumes_equal(actual: object, expected: object, step: object) -> bool:
    actual_dec = _finite_decimal(actual, "actual_volume")
    expected_dec = _finite_decimal(expected, "expected_volume")
    return abs(actual_dec - expected_dec) <= _volume_tolerance(step)


def _price_tolerance(info, digits: int | None = None) -> Decimal:
    tick_size = _finite_decimal(
        getattr(info, "trade_tick_size", 0.0) or 0.0, "tick_size"
    )
    symbol_digits = int(getattr(info, "digits", 2) or 2)
    if digits is not None:
        symbol_digits = int(digits)
    if tick_size <= 0:
        tick_size = Decimal(1).scaleb(-symbol_digits)
    return tick_size / Decimal(2)


def _price_matches(actual: object, expected: object, info) -> bool:
    actual_dec = _finite_decimal(actual, "actual_price")
    expected_dec = _finite_decimal(expected, "expected_price")
    if expected_dec < 0 or actual_dec < 0:
        return False
    return abs(actual_dec - expected_dec) <= _price_tolerance(info)


def _tick_tolerance(info, digits: int) -> float:
    return float(_price_tolerance(info, digits))


def _locked_call(client, fn, *, timeout: float | None = None, ambiguous: bool = False):
    wait = 2.0 if timeout is None else max(0.01, timeout)
    lock = _rpyc_lock()
    if not lock.acquire(timeout=wait):
        message = f"rpyc lock busy for {wait:.2f}s"
        if ambiguous:
            raise AmbiguousExecution(message)
        raise TransientFailure(message)
    try:
        return fn()
    finally:
        lock.release()


class _ClientSession:
    def __init__(self) -> None:
        self._client = None
        with _rpyc_lock():
            self._client = connect()

    def close(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            with _rpyc_lock():
                close_rpyc(client)

    def call_fn(
        self,
        label: str,
        fn,
        *,
        timeout: float | None = None,
        ambiguous: bool = False,
        retry: bool = True,
    ):
        wait = 2.0 if timeout is None else max(0.01, timeout)
        transport_error: Exception | None = None
        attempts = (0, 1) if retry else (0,)
        lock = _rpyc_lock()
        for attempt in attempts:
            if not lock.acquire(timeout=wait):
                message = f"rpyc lock busy for {wait:.2f}s"
                if ambiguous:
                    raise AmbiguousExecution(message)
                raise TransientFailure(message)
            try:
                if self._client is None:
                    try:
                        self._client = connect()
                    except (OSError, RuntimeError, EOFError) as exc:
                        transport_error = exc
                        self._client = None
                if self._client is not None:
                    try:
                        return fn(self._client)
                    except (EOFError, OSError, ConnectionError) as exc:
                        transport_error = exc
                        broken = self._client
                        self._client = None
                        try:
                            close_rpyc(broken)
                        except (OSError, EOFError, RuntimeError) as close_exc:
                            log_event(
                                "rpyc_close_failed",
                                method=label,
                                error=str(close_exc),
                            )
            finally:
                lock.release()
            if attempt == 0 and retry:
                log_event(
                    "rpyc_reconnect",
                    method=label,
                    error=str(transport_error),
                )
                continue
            if transport_error is not None:
                if ambiguous:
                    raise AmbiguousExecution(
                        f"rpyc {label} transport error: {transport_error}"
                    ) from transport_error
                raise TransientFailure(
                    f"rpyc {label} transport error: {transport_error}"
                ) from transport_error
        raise RuntimeError(f"rpyc {label} failed without an error")

    def call(
        self,
        method: str,
        *args,
        timeout: float | None = None,
        ambiguous: bool = False,
    ):
        retry = method != "order_send"
        if method == "order_send":
            ambiguous = True

        def invoke(client):
            return getattr(client, method)(*args)

        return self.call_fn(
            method,
            invoke,
            timeout=timeout,
            ambiguous=ambiguous,
            retry=retry,
        )

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)

        def method(*args):
            return self.call(name, *args)

        return method

    def deals(
        self,
        days: int,
        tz_offset_seconds: int | None,
        dst_zone: ZoneInfo | None,
        *,
        timeout: float | None = None,
        ambiguous: bool = False,
    ):
        def invoke(client):
            return deals_payload(client, days, tz_offset_seconds, dst_zone)

        return self.call_fn("deals", invoke, timeout=timeout, ambiguous=ambiguous)


def _client_call(
    client,
    method: str,
    *args,
    timeout: float | None = None,
    ambiguous: bool = False,
):
    if isinstance(client, _ClientSession):
        return client.call(method, *args, timeout=timeout, ambiguous=ambiguous)

    def invoke():
        return getattr(client, method)(*args)

    return _locked_call(client, invoke, timeout=timeout, ambiguous=ambiguous)


def _client_deals(
    client,
    days: int,
    tz_offset_seconds: int | None = None,
    dst_zone: ZoneInfo | None = None,
    *,
    timeout: float | None = None,
    ambiguous: bool = False,
):
    if isinstance(client, _ClientSession):
        return client.deals(
            days,
            tz_offset_seconds,
            dst_zone,
            timeout=timeout,
            ambiguous=ambiguous,
        )

    def invoke():
        return deals_payload(client, days, tz_offset_seconds, dst_zone)

    return _locked_call(client, invoke, timeout=timeout, ambiguous=ambiguous)


def _client_symbol_info(client, symbol: str):
    info = _client_call(client, "symbol_info", symbol)
    if info is None:
        raise ValueError(f"symbol {symbol!r} not found")
    return info


def _order_result_volume(
    result, requested_volume: Decimal, step: Decimal
) -> Decimal | None:
    volume_attr = getattr(result, "volume", None)
    if volume_attr is None:
        return None
    try:
        filled = _finite_decimal(volume_attr, "filled_volume")
    except ValueError as exc:
        raise AmbiguousExecution(
            f"order volume evidence invalid: {exc}",
            retcode=int(getattr(result, "retcode", 0) or 0),
            comment=str(getattr(result, "comment", "") or ""),
        ) from exc
    if filled <= 0 or not _volumes_equal(filled, requested_volume, step):
        raise AmbiguousExecution(
            "order volume evidence mismatch: "
            f"requested={requested_volume} filled={filled}",
            retcode=int(getattr(result, "retcode", 0) or 0),
            comment=str(getattr(result, "comment", "") or ""),
        )
    return filled


def order_payload(client: MetaTrader5, body: dict) -> dict:
    symbol = str(body["symbol"]).strip()
    if not symbol:
        raise ValueError("symbol is required")
    if not client.symbol_select(symbol, True):
        raise ValueError(f"symbol {symbol!r} is not selectable")
    info = _symbol_info(client, symbol)
    side_str = body["side"]
    if side_str not in ("buy", "sell"):
        raise ValueError(f"invalid side {side_str!r}")
    side = 0 if side_str == "buy" else 1
    volume_dec = _validate_volume(body["volume"], info)
    step = _finite_decimal(getattr(info, "volume_step", 0) or 0, "volume_step")
    tick = client.symbol_info_tick(symbol)
    if tick is None:
        raise ValueError(f"no tick for {symbol!r}")
    price = float(tick.ask) if side == 0 else float(tick.bid)
    if price <= 0:
        raise ValueError(f"invalid tick price for {symbol!r}: {price}")
    request = {
        "action": TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": float(volume_dec),
        "type": side,
        "price": round_price(client, symbol, price),
        "deviation": int(body.get("deviation", 20)),
        "type_filling": resolve_filling_mode(client, symbol),
        "magic": int(body.get("magic", 0)),
        "comment": body.get("comment", "hermes-quant"),
    }
    if body.get("sl") is not None:
        sl_dec = _nonnegative_decimal(body["sl"], "sl")
        request["sl"] = round_price(client, symbol, float(sl_dec))
    if body.get("tp") is not None:
        tp_dec = _nonnegative_decimal(body["tp"], "tp")
        request["tp"] = round_price(client, symbol, float(tp_dec))
    result = client.order_send(request)
    if result is None:
        raise AmbiguousExecution(
            f"order_send returned None; order state unknown: {client.last_error()}"
        )
    try:
        retcode = int(result.retcode)
    except (AttributeError, TypeError, ValueError) as exc:
        raise AmbiguousExecution(
            f"order_send returned malformed result: {exc}"
        ) from exc
    comment = str(getattr(result, "comment", "") or "")
    if retcode in PENDING_RETCODES:
        raise AmbiguousExecution(
            f"order pending retcode={retcode} comment={comment}",
            retcode=retcode,
            comment=comment,
        )
    if retcode != DONE_RETCODE:
        if retcode in DEFINITE_REJECT_RETCODES:
            raise BrokerRejected(
                f"order rejected retcode={retcode} comment={comment}",
                retcode=retcode,
                comment=comment,
            )
        raise AmbiguousExecution(
            f"order ambiguous retcode={retcode} comment={comment}",
            retcode=retcode,
            comment=comment,
        )
    try:
        ticket = int(getattr(result, "order", 0) or 0)
        fill_price_dec = _finite_decimal(
            getattr(result, "price", 0.0) or 0.0, "fill_price"
        )
    except (TypeError, ValueError, AttributeError) as exc:
        raise AmbiguousExecution(
            f"order retcode=10009 with malformed evidence: {exc}",
            retcode=retcode,
            comment=comment,
        ) from exc
    fill_price = float(fill_price_dec)
    if ticket <= 0 or fill_price <= 0:
        raise AmbiguousExecution(
            "order retcode=10009 without fill evidence "
            f"ticket={ticket} price={fill_price} comment={comment}",
            retcode=retcode,
            comment=comment,
        )
    out = {
        "retcode": retcode,
        "ticket": ticket,
        "price": fill_price,
        "comment": comment,
    }
    filled = _order_result_volume(result, volume_dec, step)
    if filled is not None:
        out["volume"] = float(filled)
    return out


def _close_deal_price(
    client: MetaTrader5,
    ticket: int,
    tz_offset_seconds: int | None = None,
    dst_zone: ZoneInfo | None = None,
    *,
    expected_volume: object | None = None,
    info=None,
    deadline: float | None = None,
    start_error: str = "",
) -> float:
    if deadline is None:
        deadline = time.monotonic() + max(0.01, float(GUI_CONFIRM_TIMEOUT))
    step = (
        _finite_decimal(getattr(info, "volume_step", 0) or 0, "volume_step")
        if info is not None
        else Decimal(0)
    )
    last_error = start_error
    while time.monotonic() < deadline:
        remaining = max(0.05, deadline - time.monotonic())
        try:
            deals = _client_deals(
                client,
                1,
                tz_offset_seconds,
                dst_zone,
                timeout=remaining,
                ambiguous=True,
            )
        except (BridgeError, RuntimeError, OSError, EOFError) as exc:
            last_error = str(exc)
            time.sleep(min(GUI_POLL_INTERVAL, max(0.0, deadline - time.monotonic())))
            continue
        matching = []
        for deal in deals:
            try:
                position_id = int(deal.get("position", 0))
                entry = int(deal.get("entry", 0))
                deal_price = float(deal.get("price", 0.0) or 0.0)
                deal_volume = deal.get("volume")
                if position_id != ticket or entry not in EXIT_DEAL_ENTRIES:
                    continue
                if not deal_price > 0 or deal_volume is None:
                    continue
                volume_dec = _finite_decimal(deal_volume, "deal_volume")
                if volume_dec <= 0:
                    continue
                if expected_volume is not None and not _volumes_equal(
                    volume_dec, expected_volume, step
                ):
                    continue
            except (TypeError, ValueError):
                continue
            matching.append(deal)
        if matching:
            latest = max(
                matching,
                key=lambda deal: (
                    int(deal.get("time", 0) or 0),
                    int(deal.get("ticket", 0) or 0),
                ),
            )
            return float(latest["price"])
        last_error = "no matching closing deal/volume observed"
        time.sleep(min(GUI_POLL_INTERVAL, max(0.0, deadline - time.monotonic())))
    detail = f" ({last_error})" if last_error else ""
    raise AmbiguousExecution(
        f"gui close filled but closing deal for ticket {ticket} "
        f"volume={expected_volume} entry in {EXIT_DEAL_ENTRIES} was not found"
        f" within the confirmation deadline{detail}",
        details={"ticket": ticket},
    )


def close_payload(client: MetaTrader5, body: dict) -> dict:
    ticket = int(body["ticket"])
    if ticket <= 0:
        raise ValueError("ticket must be > 0")
    all_positions = client.positions_get()
    if all_positions is None:
        raise RuntimeError(f"positions_get returned None: {client.last_error()}")
    rows = [p for p in all_positions if int(p.ticket) == ticket]
    if not rows:
        raise ValueError(f"position {ticket} not found")
    position = rows[0]
    if not client.symbol_select(position.symbol, True):
        raise ValueError(f"symbol {position.symbol!r} is not selectable")
    info = _symbol_info(client, position.symbol)
    volume_dec = _validate_volume(position.volume, info)
    tick = client.symbol_info_tick(position.symbol)
    if tick is None:
        raise ValueError(f"no tick for {position.symbol!r}")
    close_side = 1 if int(position.type) == 0 else 0
    price = float(tick.bid) if close_side == 1 else float(tick.ask)
    if price <= 0:
        raise ValueError(f"invalid tick price for {position.symbol!r}: {price}")
    request = {
        "action": TRADE_ACTION_DEAL,
        "position": ticket,
        "symbol": position.symbol,
        "volume": float(volume_dec),
        "type": close_side,
        "price": round_price(client, position.symbol, price),
        "deviation": int(body.get("deviation", 20)),
        "type_filling": resolve_filling_mode(client, position.symbol),
        "magic": int(position.magic),
    }
    result = client.order_send(request)
    if result is None:
        raise AmbiguousExecution(
            f"close order_send returned None; close state unknown: "
            f"{client.last_error()}"
        )
    try:
        retcode = int(result.retcode)
    except (AttributeError, TypeError, ValueError) as exc:
        raise AmbiguousExecution(
            f"close order_send returned malformed result: {exc}"
        ) from exc
    comment = str(getattr(result, "comment", "") or "")
    if retcode in PENDING_RETCODES:
        raise AmbiguousExecution(
            f"close pending retcode={retcode} comment={comment}",
            retcode=retcode,
            comment=comment,
        )
    if retcode != DONE_RETCODE:
        if retcode in DEFINITE_REJECT_RETCODES:
            raise BrokerRejected(
                f"close rejected retcode={retcode} comment={comment}",
                retcode=retcode,
                comment=comment,
            )
        raise AmbiguousExecution(
            f"close ambiguous retcode={retcode} comment={comment}",
            retcode=retcode,
            comment=comment,
        )
    try:
        deadline = time.monotonic() + max(0.01, float(GUI_CONFIRM_TIMEOUT))
        last_error = ""
        while time.monotonic() < deadline:
            try:
                current = client.positions_get()
            except (RuntimeError, OSError, EOFError) as exc:
                last_error = str(exc)
                time.sleep(
                    min(GUI_POLL_INTERVAL, max(0.0, deadline - time.monotonic()))
                )
                continue
            if current is None:
                last_error = f"positions_get returned None: {client.last_error()}"
                time.sleep(
                    min(GUI_POLL_INTERVAL, max(0.0, deadline - time.monotonic()))
                )
                continue
            if not any(int(p.ticket) == ticket for p in current):
                deal_price = _close_deal_price(
                    client,
                    ticket,
                    expected_volume=volume_dec,
                    info=info,
                    deadline=deadline,
                    start_error=last_error,
                )
                return {
                    "retcode": retcode,
                    "price": deal_price,
                    "volume": float(volume_dec),
                    "comment": comment,
                }
            time.sleep(min(GUI_POLL_INTERVAL, max(0.0, deadline - time.monotonic())))
        detail = f" ({last_error})" if last_error else ""
        raise AmbiguousExecution(
            f"close not confirmed within {float(GUI_CONFIRM_TIMEOUT)}s for "
            f"ticket {ticket}: position still open{detail}",
            details={"ticket": ticket},
        )
    except (DefiniteRejection, AmbiguousExecution):
        raise
    except (RuntimeError, OSError, EOFError, ValueError, TypeError, KeyError) as exc:
        raise AmbiguousExecution(
            f"close confirmation failed after submission: {exc}",
            details={"ticket": ticket},
        ) from exc


def modify_payload(client: MetaTrader5, body: dict) -> dict:
    ticket = int(body["ticket"])
    if ticket <= 0:
        raise ValueError("ticket must be > 0")
    all_positions = client.positions_get()
    if all_positions is None:
        raise RuntimeError(f"positions_get returned None: {client.last_error()}")
    rows = [p for p in all_positions if int(p.ticket) == ticket]
    if not rows:
        raise ValueError(f"position {ticket} not found")
    position = rows[0]
    if "sl" not in body and "tp" not in body:
        raise ValueError("sl or tp required")
    if not client.symbol_select(position.symbol, True):
        raise ValueError(f"symbol {position.symbol!r} is not selectable")
    info = _symbol_info(client, position.symbol)
    current_sl = float(getattr(position, "sl", 0.0) or 0.0)
    current_tp = float(getattr(position, "tp", 0.0) or 0.0)
    if "sl" in body and body.get("sl") is not None:
        sl = round_price(
            client, position.symbol, float(_nonnegative_decimal(body["sl"], "sl"))
        )
    else:
        sl = current_sl
    if "tp" in body and body.get("tp") is not None:
        tp = round_price(
            client, position.symbol, float(_nonnegative_decimal(body["tp"], "tp"))
        )
    else:
        tp = current_tp
    request = {
        "action": TRADE_ACTION_SLTP,
        "position": ticket,
        "symbol": position.symbol,
        "sl": sl,
        "tp": tp,
    }
    result = client.order_send(request)
    if result is None:
        raise AmbiguousExecution(
            f"modify order_send returned None; modify state unknown: "
            f"{client.last_error()}"
        )
    try:
        retcode = int(result.retcode)
    except (AttributeError, TypeError, ValueError) as exc:
        raise AmbiguousExecution(
            f"modify order_send returned malformed result: {exc}"
        ) from exc
    comment = str(getattr(result, "comment", "") or "")
    if retcode in PENDING_RETCODES:
        raise AmbiguousExecution(
            f"modify pending retcode={retcode} comment={comment}",
            retcode=retcode,
            comment=comment,
        )
    if retcode != DONE_RETCODE:
        if retcode in DEFINITE_REJECT_RETCODES:
            raise BrokerRejected(
                f"modify rejected retcode={retcode} comment={comment}",
                retcode=retcode,
                comment=comment,
            )
        raise AmbiguousExecution(
            f"modify ambiguous retcode={retcode} comment={comment}",
            retcode=retcode,
            comment=comment,
        )
    try:
        result_price = float(
            _finite_decimal(getattr(result, "price", 0.0) or 0.0, "price")
        )
        result_order = int(getattr(result, "order", 0) or 0)
    except (TypeError, ValueError, AttributeError) as exc:
        raise AmbiguousExecution(
            f"modify retcode=10009 with malformed evidence: {exc}",
            retcode=retcode,
            comment=comment,
        ) from exc
    if result_price < 0 or result_order not in (0, ticket):
        raise AmbiguousExecution(
            "modify retcode=10009 with invalid evidence "
            f"ticket={result_order} price={result_price} comment={comment}",
            retcode=retcode,
            comment=comment,
        )
    try:
        deadline = time.monotonic() + max(0.01, float(GUI_CONFIRM_TIMEOUT))
        last_state = ""
        while time.monotonic() < deadline:
            try:
                current = client.positions_get()
            except (RuntimeError, OSError, EOFError) as exc:
                last_state = str(exc)
                time.sleep(
                    min(GUI_POLL_INTERVAL, max(0.0, deadline - time.monotonic()))
                )
                continue
            if current is None:
                last_state = f"positions_get returned None: {client.last_error()}"
                time.sleep(
                    min(GUI_POLL_INTERVAL, max(0.0, deadline - time.monotonic()))
                )
                continue
            updated = next((p for p in current if int(p.ticket) == ticket), None)
            if updated is None:
                raise AmbiguousExecution(
                    f"modify position {ticket} disappeared before confirmation",
                    retcode=retcode,
                    comment=comment,
                    details={"ticket": ticket},
                )
            if _price_matches(getattr(updated, "sl", 0.0), sl, info) and _price_matches(
                getattr(updated, "tp", 0.0), tp, info
            ):
                return {
                    "retcode": retcode,
                    "sl": sl,
                    "tp": tp,
                    "comment": comment,
                }
            last_state = (
                f"sl={getattr(updated, 'sl', 0.0)} tp={getattr(updated, 'tp', 0.0)}"
            )
            time.sleep(min(GUI_POLL_INTERVAL, max(0.0, deadline - time.monotonic())))
        raise AmbiguousExecution(
            f"modify not confirmed within {float(GUI_CONFIRM_TIMEOUT)}s for "
            f"ticket {ticket}: {last_state}",
            retcode=retcode,
            comment=comment,
            details={"ticket": ticket},
        )
    except (DefiniteRejection, AmbiguousExecution):
        raise
    except (RuntimeError, OSError, EOFError, ValueError, TypeError, KeyError) as exc:
        raise AmbiguousExecution(
            f"modify confirmation failed after submission: {exc}",
            retcode=retcode,
            comment=comment,
            details={"ticket": ticket},
        ) from exc


@dataclass(frozen=True)
class _GuiBudgets:
    op_deadline: float
    gui_http_timeout: float
    gui_deadline_ms: int


def _parse_deadline_header(headers) -> int | None:
    raw = headers.get(DEADLINE_HEADER)
    if raw is None or not str(raw).strip():
        return None
    try:
        value = int(str(raw).strip())
    except ValueError as exc:
        raise ValueError(f"invalid {DEADLINE_HEADER} {raw!r}") from exc
    if value <= 0:
        raise ValueError(f"invalid {DEADLINE_HEADER} {raw!r}")
    return value


def _gui_budgets() -> _GuiBudgets:
    now_mono = time.monotonic()
    gui_timeout = max(0.05, float(GUI_TIMEOUT))
    confirm_timeout = max(0.01, float(GUI_CONFIRM_TIMEOUT))
    budget = gui_timeout + confirm_timeout
    incoming = _REQUEST_DEADLINE_MS.get()
    if incoming is not None:
        remaining = incoming / 1000.0 - time.time()
        if remaining <= 0:
            raise DefiniteRejection("deadline expired before submission")
        budget = min(budget, remaining)
    op_deadline = now_mono + budget
    header_seconds = max(
        0.0,
        min(gui_timeout - GUI_FOCUS_SAFETY_MARGIN, budget - GUI_FOCUS_SAFETY_MARGIN),
    )
    gui_deadline_ms = int((time.time() + header_seconds) * 1000.0)
    if incoming is not None:
        gui_deadline_ms = min(gui_deadline_ms, incoming)
    gui_http_timeout = max(0.05, min(gui_timeout, budget))
    return _GuiBudgets(
        op_deadline=op_deadline,
        gui_http_timeout=gui_http_timeout,
        gui_deadline_ms=gui_deadline_ms,
    )


def _acquire_gui_lock(deadline_mono: float, what: str) -> None:
    remaining = deadline_mono - time.monotonic()
    if remaining <= 0:
        raise TransientFailure(f"deadline expired waiting for GUI lock ({what})")
    if not _gui_lock().acquire(timeout=min(remaining, max(0.05, GUI_LOCK_WAIT))):
        raise TransientFailure(f"GUI operation lock busy for {GUI_LOCK_WAIT}s ({what})")


def _current_operation_id() -> str:
    existing = _REQUEST_OPERATION_ID.get()
    if existing:
        return existing
    return uuid.uuid4().hex


def _gui_call(
    path: str, payload: dict | None = None, timeout: float | None = None
) -> dict:
    _, _, gui_url = _current_mt5_target()
    url = f"{gui_url}{path}"
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"} if data is not None else {}
    call_deadline = _CALL_DEADLINE_MS.get()
    if call_deadline is not None:
        headers[DEADLINE_HEADER] = str(int(call_deadline))
    operation_id = _CALL_OPERATION_ID.get() or _REQUEST_OPERATION_ID.get()
    if operation_id:
        headers[OPERATION_ID_HEADER] = operation_id
    req = urllib.request.Request(
        url,
        data=data,
        method="GET" if payload is None else "POST",
        headers=headers,
    )
    mutation = path in MUTATION_PATHS
    request_timeout = timeout or GUI_TIMEOUT
    try:
        with urllib.request.urlopen(req, timeout=request_timeout) as resp:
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
        details = out or {"raw": detail}
        if 400 <= exc.code < 500:
            if out.get("ambiguous") is True or (
                out.get("submitted") is True and not out.get("rejected")
            ):
                raise AmbiguousExecution(
                    f"gui agent {path}: HTTP {exc.code}: {message}",
                    details=details,
                ) from exc
            raise DefiniteRejection(
                f"gui agent {path}: HTTP {exc.code}: {message}",
                details=details,
            ) from exc
        if mutation:
            raise AmbiguousExecution(
                f"gui agent {path}: HTTP {exc.code}: {message}",
                details=details,
            ) from exc
        raise TransientFailure(
            f"gui agent {path}: HTTP {exc.code}: {message}", details=details
        ) from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        if mutation:
            raise AmbiguousExecution(
                f"gui agent {path}: {exc}; submission state unknown",
                details={"path": path},
            ) from exc
        raise TransientFailure(f"gui agent {path}: {exc}") from exc
    try:
        out = json.loads(body or b"{}")
    except json.JSONDecodeError as exc:
        if mutation:
            raise AmbiguousExecution(
                f"gui agent {path}: invalid JSON response after submission request"
            ) from exc
        raise TransientFailure(f"gui agent {path}: invalid JSON response") from exc
    if not isinstance(out, dict):
        if mutation:
            raise AmbiguousExecution(f"gui agent {path}: non-object JSON response")
        raise TransientFailure(f"gui agent {path}: non-object JSON response")
    if out.get("ok") is not True:
        message = str(out.get("error", "request failed"))
        if out.get("rejected") is True or (
            out.get("submitted") is False and out.get("ambiguous") is not True
        ):
            raise DefiniteRejection(f"gui agent {path}: {message}", details=out)
        if mutation:
            raise AmbiguousExecution(f"gui agent {path}: {message}", details=out)
        raise TransientFailure(f"gui agent {path}: {message}", details=out)
    return out


def _check_gui_rejection(deadline: float) -> None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return
    try:
        out = _gui_call("/status", timeout=max(0.05, min(0.5, remaining)))
    except (BridgeError, RuntimeError, OSError, EOFError):
        return
    dialogs = out.get("dialogs")
    if not isinstance(dialogs, list):
        return
    blocking_categories = {
        "error",
        "login",
        "connection",
        "confirmation",
    }
    blockers = [
        dialog
        for dialog in dialogs
        if isinstance(dialog, dict)
        and str(dialog.get("category", "")).casefold() in blocking_categories
    ]
    if not blockers:
        return
    first = blockers[0]
    category = first.get("category", "error")
    title = first.get("title", "")
    text = first.get("text", "")
    raise DefiniteRejection(
        f"broker GUI dialog blocked/rejected request: [{category}] {title}: {text}",
        details={"dialogs": dialogs, "dialog": first},
    )


def _wait_for_position(
    client: MetaTrader5,
    before: dict[int, object],
    symbol: str,
    side: str,
    volume: float,
    sl: float,
    tp: float,
    info,
    *,
    deadline: float | None = None,
    status_poll=None,
) -> object:
    step = _finite_decimal(getattr(info, "volume_step", 0) or 0, "volume_step")
    expected_volume = _finite_decimal(volume, "volume")
    expected_type = 0 if side == "buy" else 1
    configured_timeout = max(0.01, float(GUI_CONFIRM_TIMEOUT))
    if deadline is None:
        deadline = time.monotonic() + configured_timeout
    last_state = ""
    while time.monotonic() < deadline:
        remaining = max(0.05, deadline - time.monotonic())
        try:
            rows = _client_call(
                client,
                "positions_get",
                timeout=min(1.0, remaining),
                ambiguous=True,
            )
        except BridgeError as exc:
            last_state = str(exc)
            rows = None
        if rows is None:
            if not last_state:
                last_state = "positions_get returned None"
        else:
            current = {int(p.ticket): p for p in rows}
            new_positions = [
                position for ticket, position in current.items() if ticket not in before
            ]
            if len(new_positions) > 1:
                raise AmbiguousExecution(
                    "multiple new positions opened during GUI order: "
                    f"{[int(p.ticket) for p in new_positions]}"
                )
            if len(new_positions) == 1:
                candidate = new_positions[0]
                if str(candidate.symbol) != symbol:
                    raise AmbiguousExecution(
                        f"unexpected new position opened for {candidate.symbol!r} "
                        f"while ordering {symbol!r}"
                    )
                if int(getattr(candidate, "type", -1)) != expected_type:
                    raise AmbiguousExecution(
                        f"new position for {symbol} has wrong side "
                        f"type={getattr(candidate, 'type', None)} expected={expected_type}"
                    )
                if int(getattr(candidate, "magic", 0) or 0) != 0:
                    raise AmbiguousExecution(
                        f"new position for {symbol} has non-manual magic "
                        f"{getattr(candidate, 'magic', None)}"
                    )
                if not _volumes_equal(candidate.volume, expected_volume, step):
                    raise AmbiguousExecution(
                        f"position volume mismatch for {symbol}: "
                        f"requested={expected_volume} actual={candidate.volume} "
                        "(partial fill or wrong volume is ambiguous)",
                        details={
                            "ticket": int(candidate.ticket),
                            "requested_volume": float(expected_volume),
                            "actual_volume": float(candidate.volume),
                        },
                    )
                price_open = float(getattr(candidate, "price_open", 0.0) or 0.0)
                if price_open <= 0:
                    last_state = f"position price_open invalid: {price_open}"
                elif not _price_matches(getattr(candidate, "sl", 0.0), sl, info):
                    last_state = (
                        f"sl mismatch: actual={getattr(candidate, 'sl', 0.0)} "
                        f"expected={sl}"
                    )
                elif not _price_matches(getattr(candidate, "tp", 0.0), tp, info):
                    last_state = (
                        f"tp mismatch: actual={getattr(candidate, 'tp', 0.0)} "
                        f"expected={tp}"
                    )
                else:
                    return candidate
            else:
                for ticket, position in current.items():
                    if ticket not in before:
                        continue
                    if str(position.symbol) != symbol:
                        continue
                    if int(getattr(position, "type", -1)) != expected_type:
                        continue
                    prior_volume = _finite_decimal(
                        before[ticket].volume, "before_volume"
                    )
                    expected_increased = prior_volume + expected_volume
                    actual_volume = _finite_decimal(position.volume, "position_volume")
                    if not _volumes_equal(actual_volume, prior_volume, step) and (
                        not _volumes_equal(actual_volume, expected_increased, step)
                    ):
                        raise AmbiguousExecution(
                            f"existing position volume changed unexpectedly for "
                            f"{symbol}: prior={prior_volume} actual={actual_volume} "
                            f"expected_increase={expected_increased}",
                            details={"ticket": ticket},
                        )
                    if _volumes_equal(actual_volume, expected_increased, step):
                        if _price_matches(
                            getattr(position, "sl", 0.0), sl, info
                        ) and _price_matches(getattr(position, "tp", 0.0), tp, info):
                            return position
                        last_state = "existing position stops not updated"
        if time.monotonic() >= deadline:
            break
        if status_poll is not None:
            status_poll(deadline)
        time.sleep(min(float(GUI_POLL_INTERVAL), max(0.0, deadline - time.monotonic())))
    raise AmbiguousExecution(
        f"gui order not confirmed within {configured_timeout}s: "
        f"symbol={symbol} side={side} volume={volume} sl={sl} tp={tp}"
        + (f" ({last_state})" if last_state else ""),
        details={"symbol": symbol, "side": side, "volume": volume},
    )


def order_payload_gui(client: MetaTrader5, body: dict) -> dict:
    symbol = str(body["symbol"]).strip()
    if not symbol:
        raise ValueError("symbol is required")
    side_str = str(body["side"]).strip().lower()
    if side_str not in ("buy", "sell"):
        raise ValueError(f"invalid side {side_str!r}")
    budgets = _gui_budgets()
    _acquire_gui_lock(budgets.op_deadline, "order")
    try:
        if not _client_call(client, "symbol_select", symbol, True, ambiguous=False):
            raise ValueError(f"symbol {symbol!r} is not selectable")
        info = _client_symbol_info(client, symbol)
        volume_dec = _validate_volume(body["volume"], info)
        step = _finite_decimal(getattr(info, "volume_step", 0) or 0, "volume_step")
        digits = int(getattr(info, "digits", 2) or 2)
        sl = _round_price_info(
            info, body.get("sl") if body.get("sl") is not None else 0.0
        )
        tp = _round_price_info(
            info, body.get("tp") if body.get("tp") is not None else 0.0
        )
        rows = _client_call(client, "positions_get", ambiguous=False)
        if rows is None:
            raise TransientFailure(
                f"positions_get returned None before GUI order: {client.last_error()}"
            )
        before = {int(p.ticket): p for p in rows}
        payload = {
            "symbol": symbol,
            "side": side_str,
            "volume": _format_volume(volume_dec, step),
            "sl": f"{sl:.{digits}f}",
            "tp": f"{tp:.{digits}f}",
            "expected_volume": float(volume_dec),
            "expected_sl": sl,
            "expected_tp": tp,
            "digits": digits,
            "volume_step": float(step),
        }
        operation_id = _current_operation_id()
        request_token = _REQUEST_OPERATION_ID.set(operation_id)
        try:
            deadline_token = _CALL_DEADLINE_MS.set(budgets.gui_deadline_ms)
            operation_token = _CALL_OPERATION_ID.set(operation_id)
            try:
                gui = _gui_call("/order", payload, timeout=budgets.gui_http_timeout)
            finally:
                _CALL_DEADLINE_MS.reset(deadline_token)
                _CALL_OPERATION_ID.reset(operation_token)
            try:
                confirm_deadline = min(
                    budgets.op_deadline,
                    time.monotonic() + max(0.01, float(GUI_CONFIRM_TIMEOUT)),
                )
                position = _wait_for_position(
                    client,
                    before,
                    symbol,
                    side_str,
                    float(volume_dec),
                    sl,
                    tp,
                    info,
                    deadline=confirm_deadline,
                    status_poll=_check_gui_rejection,
                )
                ticket = int(position.ticket)
                pos_price = float(position.price_open)
                pos_volume = float(position.volume)
                if ticket <= 0 or pos_price <= 0 or pos_volume <= 0:
                    raise AmbiguousExecution(
                        f"gui order returned invalid position evidence: "
                        f"ticket={ticket} price={pos_price} volume={pos_volume}"
                    )
                if not _volumes_equal(pos_volume, volume_dec, step):
                    raise AmbiguousExecution(
                        f"gui order volume differs from requested: "
                        f"requested={volume_dec} actual={pos_volume}"
                    )
                log_event(
                    "heretic_order",
                    operation_id=operation_id,
                    symbol=symbol,
                    side=side_str,
                    ticket=ticket,
                    volume=pos_volume,
                    gui_ms=gui.get("latency_ms"),
                )
                return {
                    "retcode": DONE_RETCODE,
                    "ticket": ticket,
                    "price": pos_price,
                    "volume": pos_volume,
                    "comment": "gui",
                }
            except (DefiniteRejection, AmbiguousExecution):
                raise
            except (
                RuntimeError,
                OSError,
                EOFError,
                ValueError,
                TypeError,
                KeyError,
            ) as exc:
                raise AmbiguousExecution(
                    f"gui order confirmation failed after submission: {exc}"
                ) from exc
        finally:
            _REQUEST_OPERATION_ID.reset(request_token)
    finally:
        _gui_lock().release()


def close_payload_gui(
    client: MetaTrader5,
    body: dict,
    tz_offset_seconds: int | None = None,
    dst_zone: ZoneInfo | None = None,
) -> dict:
    ticket = int(body["ticket"])
    if ticket <= 0:
        raise ValueError("ticket must be > 0")
    budgets = _gui_budgets()
    _acquire_gui_lock(budgets.op_deadline, "close")
    try:
        rows = _client_call(client, "positions_get", ambiguous=False)
        if rows is None:
            raise TransientFailure(
                f"positions_get returned None before GUI close: {client.last_error()}"
            )
        matches = [p for p in rows if int(p.ticket) == ticket]
        if not matches:
            raise ValueError(f"position {ticket} not found")
        position = matches[0]
        info = _client_symbol_info(client, position.symbol)
        volume_dec = _validate_volume(position.volume, info)
        step = _finite_decimal(getattr(info, "volume_step", 0) or 0, "volume_step")
        payload = {
            "ticket": ticket,
            "volume": _format_volume(volume_dec, step),
            "expected_volume": float(volume_dec),
            "volume_step": float(step),
        }
        operation_id = _current_operation_id()
        request_token = _REQUEST_OPERATION_ID.set(operation_id)
        try:
            deadline_token = _CALL_DEADLINE_MS.set(budgets.gui_deadline_ms)
            operation_token = _CALL_OPERATION_ID.set(operation_id)
            try:
                _gui_call("/close", payload, timeout=budgets.gui_http_timeout)
            finally:
                _CALL_DEADLINE_MS.reset(deadline_token)
                _CALL_OPERATION_ID.reset(operation_token)
            try:
                confirm_deadline = min(
                    budgets.op_deadline,
                    time.monotonic() + max(0.01, float(GUI_CONFIRM_TIMEOUT)),
                )
                last_error = ""
                while time.monotonic() < confirm_deadline:
                    remaining = max(0.05, confirm_deadline - time.monotonic())
                    try:
                        current = _client_call(
                            client,
                            "positions_get",
                            timeout=min(1.0, remaining),
                            ambiguous=True,
                        )
                    except BridgeError as exc:
                        last_error = str(exc)
                        current = None
                    if current is not None and not any(
                        int(p.ticket) == ticket for p in current
                    ):
                        deal_price = _close_deal_price(
                            client,
                            ticket,
                            tz_offset_seconds,
                            dst_zone,
                            expected_volume=volume_dec,
                            info=info,
                            deadline=confirm_deadline,
                            start_error=last_error,
                        )
                        log_event(
                            "heretic_close",
                            operation_id=operation_id,
                            ticket=ticket,
                            volume=float(volume_dec),
                        )
                        return {
                            "retcode": DONE_RETCODE,
                            "price": deal_price,
                            "volume": float(volume_dec),
                        }
                    if current is None and not last_error:
                        last_error = "positions_get returned None"
                    if time.monotonic() >= confirm_deadline:
                        break
                    _check_gui_rejection(confirm_deadline)
                    time.sleep(
                        min(
                            float(GUI_POLL_INTERVAL),
                            max(0.0, confirm_deadline - time.monotonic()),
                        )
                    )
                detail = f" ({last_error})" if last_error else ""
                raise AmbiguousExecution(
                    f"gui close not confirmed within {float(GUI_CONFIRM_TIMEOUT)}s "
                    f"for ticket {ticket}{detail}",
                    details={"ticket": ticket},
                )
            except (DefiniteRejection, AmbiguousExecution):
                raise
            except (
                RuntimeError,
                OSError,
                EOFError,
                ValueError,
                TypeError,
                KeyError,
            ) as exc:
                raise AmbiguousExecution(
                    f"gui close confirmation failed after submission: {exc}",
                    details={"ticket": ticket},
                ) from exc
        finally:
            _REQUEST_OPERATION_ID.reset(request_token)
    finally:
        _gui_lock().release()


def modify_payload_gui(client: MetaTrader5, body: dict) -> dict:
    ticket = int(body["ticket"])
    if ticket <= 0:
        raise ValueError("ticket must be > 0")
    if "sl" not in body and "tp" not in body:
        raise ValueError("sl or tp required")
    budgets = _gui_budgets()
    _acquire_gui_lock(budgets.op_deadline, "modify")
    try:
        rows = _client_call(client, "positions_get", ambiguous=False)
        if rows is None:
            raise TransientFailure(
                f"positions_get returned None before GUI modify: {client.last_error()}"
            )
        matches = [p for p in rows if int(p.ticket) == ticket]
        if not matches:
            raise ValueError(f"position {ticket} not found")
        position = matches[0]
        symbol = position.symbol
        info = _client_symbol_info(client, symbol)
        digits = int(getattr(info, "digits", 2) or 2)
        step = _finite_decimal(getattr(info, "volume_step", 0) or 0, "volume_step")
        current_sl = float(getattr(position, "sl", 0.0) or 0.0)
        current_tp = float(getattr(position, "tp", 0.0) or 0.0)
        sl = (
            _round_price_info(info, body["sl"])
            if "sl" in body and body.get("sl") is not None
            else current_sl
        )
        tp = (
            _round_price_info(info, body["tp"])
            if "tp" in body and body.get("tp") is not None
            else current_tp
        )
        payload = {
            "ticket": ticket,
            "sl": f"{sl:.{digits}f}",
            "tp": f"{tp:.{digits}f}",
            "expected_sl": sl,
            "expected_tp": tp,
            "current_sl": round(current_sl, digits),
            "current_tp": round(current_tp, digits),
            "current_sl_text": f"{round(current_sl, digits):.{digits}f}",
            "current_tp_text": f"{round(current_tp, digits):.{digits}f}",
            "digits": digits,
            "volume_step": float(step),
        }
        operation_id = _current_operation_id()
        request_token = _REQUEST_OPERATION_ID.set(operation_id)
        try:
            deadline_token = _CALL_DEADLINE_MS.set(budgets.gui_deadline_ms)
            operation_token = _CALL_OPERATION_ID.set(operation_id)
            try:
                _gui_call("/modify", payload, timeout=budgets.gui_http_timeout)
            finally:
                _CALL_DEADLINE_MS.reset(deadline_token)
                _CALL_OPERATION_ID.reset(operation_token)
            try:
                confirm_deadline = min(
                    budgets.op_deadline,
                    time.monotonic() + max(0.01, float(GUI_CONFIRM_TIMEOUT)),
                )
                last_state = ""
                while time.monotonic() < confirm_deadline:
                    remaining = max(0.05, confirm_deadline - time.monotonic())
                    try:
                        current = _client_call(
                            client,
                            "positions_get",
                            timeout=min(1.0, remaining),
                            ambiguous=True,
                        )
                    except BridgeError as exc:
                        last_state = str(exc)
                        current = None
                    if current is not None:
                        updated = next(
                            (p for p in current if int(p.ticket) == ticket), None
                        )
                        if updated is None:
                            raise AmbiguousExecution(
                                f"gui modify position {ticket} disappeared before "
                                "confirmation",
                                details={"ticket": ticket},
                            )
                        if _price_matches(
                            getattr(updated, "sl", 0.0), sl, info
                        ) and _price_matches(getattr(updated, "tp", 0.0), tp, info):
                            log_event(
                                "heretic_modify",
                                operation_id=operation_id,
                                ticket=ticket,
                                sl=sl,
                                tp=tp,
                            )
                            return {
                                "retcode": DONE_RETCODE,
                                "sl": sl,
                                "tp": tp,
                                "comment": "gui",
                            }
                        last_state = (
                            f"sl={getattr(updated, 'sl', 0.0)} "
                            f"tp={getattr(updated, 'tp', 0.0)}"
                        )
                    if time.monotonic() >= confirm_deadline:
                        break
                    _check_gui_rejection(confirm_deadline)
                    time.sleep(
                        min(
                            float(GUI_POLL_INTERVAL),
                            max(0.0, confirm_deadline - time.monotonic()),
                        )
                    )
                raise AmbiguousExecution(
                    f"gui modify not confirmed within {float(GUI_CONFIRM_TIMEOUT)}s "
                    f"for ticket {ticket}" + (f" ({last_state})" if last_state else ""),
                    details={"ticket": ticket},
                )
            except (DefiniteRejection, AmbiguousExecution):
                raise
            except (
                RuntimeError,
                OSError,
                EOFError,
                ValueError,
                TypeError,
                KeyError,
            ) as exc:
                raise AmbiguousExecution(
                    f"gui modify confirmation failed after submission: {exc}",
                    details={"ticket": ticket},
                ) from exc
        finally:
            _REQUEST_OPERATION_ID.reset(request_token)
    finally:
        _gui_lock().release()


def _probe_terminal(client: MetaTrader5) -> dict:
    info = client.account_info()
    if info is None:
        raise RuntimeError("account_info returned None (no login?)")
    terminal_fn = getattr(client, "terminal_info", None)
    if not callable(terminal_fn):
        raise TypeError("terminal_info unavailable")
    terminal = terminal_fn()
    if terminal is None:
        raise RuntimeError(f"terminal_info returned None: {client.last_error()}")
    if getattr(terminal, "connected", True) is False:
        raise RuntimeError("terminal not connected")
    return {"login": getattr(info, "login", None)}


def health_probe() -> dict:
    try:
        _gui_call(
            "/healthz",
            timeout=max(0.1, min(HEALTHZ_GUI_TIMEOUT, GUI_TIMEOUT)),
        )
    except (BridgeError, RuntimeError, OSError, EOFError) as exc:
        raise TransientFailure(f"gui agent health failed: {exc}") from exc
    wait = max(0.05, float(HEALTHZ_LOCK_TIMEOUT))
    lock = _rpyc_lock()
    if not lock.acquire(timeout=wait):
        raise TransientFailure(f"rpyc lock busy for {wait:.2f}s")
    client = None
    try:
        try:
            client = connect()
            _probe_terminal(client)
        except (RuntimeError, ValueError, TypeError, OSError, EOFError) as exc:
            raise TransientFailure(f"mt5 health probe failed: {exc}") from exc
        host, _, _ = _current_mt5_target()
        return {
            "status": "ok",
            "service": "bridge",
            "trading_mode": TRADING_MODE,
            "mt5_host": host,
        }
    finally:
        try:
            if client is not None:
                close_rpyc(client)
        finally:
            lock.release()


def _dry_run_check(name: str, ok: bool, status: str, detail: str) -> dict:
    return {"name": name, "ok": bool(ok), "status": status, "detail": detail}


def _dry_run_timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _last_error_text(client) -> str:
    fn = getattr(client, "last_error", None)
    if not callable(fn):
        return ""
    try:
        return str(fn())
    except (RuntimeError, OSError, EOFError, TypeError, ValueError):
        return ""


def _finalize_dry_run(
    mode: str, symbol: str, checks: list[dict], checked_at: str
) -> dict:
    failed = [check for check in checks if not check.get("ok")]
    warnings = [check["name"] for check in checks if check.get("status") == "warn"]
    skipped = [check["name"] for check in checks if check.get("status") == "skip"]
    ok = not failed
    if ok:
        passed = len(checks) - len(warnings) - len(skipped)
        summary = f"{passed}/{len(checks)} checks passed"
        if warnings:
            summary += f"; warnings: {', '.join(warnings)}"
        if skipped:
            summary += f"; skipped: {', '.join(skipped)}"
        error = ""
    else:
        summary = (
            f"{len(failed)} of {len(checks)} checks failed: "
            f"{', '.join(str(check.get('name', '')) for check in failed)}"
        )
        error = "; ".join(
            f"{check.get('name', '')}: {check.get('detail', '')}" for check in failed
        )
    return {
        "ok": ok,
        "mode": mode,
        "symbol": symbol,
        "checked_at": checked_at,
        "summary": summary,
        "error": error,
        "checks": checks,
    }


def _dry_run_open_client():
    wait = max(0.05, float(HEALTHZ_LOCK_TIMEOUT))
    lock = _rpyc_lock()
    if not lock.acquire(timeout=wait):
        return None, None, f"rpyc lock busy for {wait:.2f}s"
    try:
        client = connect()
    except (
        RuntimeError,
        OSError,
        EOFError,
        TypeError,
        ValueError,
        AttributeError,
    ) as exc:
        lock.release()
        return None, None, f"connect failed: {exc}"
    return client, lock, ""


def _dry_run_close_client(client, lock) -> None:
    try:
        close_rpyc(client)
    finally:
        lock.release()


def _dry_run_terminal_info(client):
    fn = getattr(client, "terminal_info", None)
    if not callable(fn):
        return None, "terminal_info unavailable"
    try:
        terminal = fn()
    except (
        RuntimeError,
        OSError,
        EOFError,
        TypeError,
        ValueError,
        AttributeError,
    ) as exc:
        return None, f"terminal_info failed: {exc}"
    if terminal is None:
        return None, f"terminal_info returned None: {_last_error_text(client)}"
    return terminal, ""


def _dry_run_build(client, terminal) -> str:
    build = getattr(terminal, "build", None) if terminal is not None else None
    if build not in (None, ""):
        return str(build)
    version_fn = getattr(client, "version", None)
    if callable(version_fn):
        try:
            version = version_fn()
        except (
            RuntimeError,
            OSError,
            EOFError,
            TypeError,
            ValueError,
            AttributeError,
        ):
            version = None
        if isinstance(version, (tuple, list)) and len(version) >= 2:
            return str(version[1])
        build = getattr(version, "build", None)
        if build not in (None, ""):
            return str(build)
    return "unknown"


def _dry_run_account_check(
    client, terminal, terminal_err: str, *, require_expert: bool
) -> dict:
    if terminal is None:
        return _dry_run_check(
            "account_session",
            False,
            "fail",
            terminal_err or "terminal_info unavailable",
        )
    if getattr(terminal, "connected", False) is not True:
        return _dry_run_check(
            "account_session", False, "fail", "terminal not connected to broker"
        )
    try:
        account = client.account_info()
    except (
        RuntimeError,
        OSError,
        EOFError,
        TypeError,
        ValueError,
        AttributeError,
    ) as exc:
        return _dry_run_check(
            "account_session", False, "fail", f"account_info failed: {exc}"
        )
    if account is None:
        return _dry_run_check(
            "account_session",
            False,
            "fail",
            f"account_info returned None: {_last_error_text(client)}",
        )
    login = getattr(account, "login", None)
    server = str(getattr(account, "server", "") or "").strip()
    problems: list[str] = []
    if not login or not server:
        problems.append("account not logged in (login/server missing)")
    if getattr(account, "trade_allowed", False) is not True:
        problems.append("account trading disabled (account.trade_allowed=false)")
    if require_expert and getattr(account, "trade_expert", False) is not True:
        problems.append("expert trading disabled (account.trade_expert=false)")
    label = f"{login or '?'}@{server or '?'}"
    if problems:
        return _dry_run_check(
            "account_session", False, "fail", f"{label}: " + "; ".join(problems)
        )
    return _dry_run_check(
        "account_session",
        True,
        "pass",
        f"logged in {label}; trade_allowed=true",
    )


def _dry_run_algo_check(terminal, terminal_err: str) -> dict:
    if terminal is None:
        return _dry_run_check(
            "algo_trading",
            False,
            "fail",
            terminal_err or "terminal_info unavailable",
        )
    if bool(getattr(terminal, "tradeapi_disabled", False)):
        return _dry_run_check(
            "algo_trading",
            False,
            "fail",
            "Algo Trading is disabled (tradeapi_disabled=true); enable the Algo Trading toolbar button",
        )
    if getattr(terminal, "trade_allowed", False) is not True:
        return _dry_run_check(
            "algo_trading",
            False,
            "fail",
            "Algo Trading is disabled (trade_allowed=false); enable the Algo Trading toolbar button",
        )
    return _dry_run_check(
        "algo_trading", True, "pass", "Algo Trading enabled on terminal"
    )


def _first_available_symbol(client) -> str:
    symbols_get = getattr(client, "symbols_get", None)
    if callable(symbols_get):
        try:
            items = symbols_get()
        except (RuntimeError, OSError, EOFError, TypeError, ValueError):
            items = None
        if isinstance(items, (tuple, list)):
            for item in items:
                name = str(getattr(item, "name", "") or "").strip()
                if not name:
                    continue
                if getattr(item, "visible", True) is False:
                    continue
                trade_mode = getattr(item, "trade_mode", None)
                if trade_mode is not None:
                    try:
                        if int(trade_mode) in (0, 3):
                            continue
                    except (TypeError, ValueError):
                        continue
                return name
    total_fn = getattr(client, "symbols_total", None)
    name_fn = getattr(client, "symbol_name", None)
    if callable(total_fn) and callable(name_fn):
        try:
            total = int(total_fn())
        except (RuntimeError, OSError, EOFError, TypeError, ValueError):
            total = 0
        for index in range(total):
            try:
                name = str(name_fn(index) or "").strip()
            except (RuntimeError, OSError, EOFError, TypeError, ValueError):
                continue
            if name:
                return name
    return ""


def _resolve_dry_run_symbol(client, requested: str):
    name = requested.strip()
    if not name:
        name = _first_available_symbol(client)
        if not name:
            return "", None, None, "no visible or available symbol found"
    select_fn = getattr(client, "symbol_select", None)
    if callable(select_fn):
        try:
            if not select_fn(name, True):
                return name, None, None, f"symbol {name!r} is not selectable"
        except (
            RuntimeError,
            OSError,
            EOFError,
            TypeError,
            ValueError,
            AttributeError,
        ) as exc:
            return name, None, None, f"symbol_select({name!r}) failed: {exc}"
    symbol_info_fn = getattr(client, "symbol_info", None)
    if not callable(symbol_info_fn):
        return name, None, None, "symbol_info unavailable on the MT5 client"
    try:
        info = symbol_info_fn(name)
    except (
        RuntimeError,
        OSError,
        EOFError,
        TypeError,
        ValueError,
        AttributeError,
    ) as exc:
        return name, None, None, f"symbol_info({name!r}) failed: {exc}"
    if info is None:
        return (
            name,
            None,
            None,
            f"symbol {name!r} not found: {_last_error_text(client)}",
        )
    resolved = str(getattr(info, "name", "") or name)
    tick_fn = getattr(client, "symbol_info_tick", None)
    if not callable(tick_fn):
        return resolved, info, None, "symbol_info_tick unavailable on the MT5 client"
    try:
        tick = tick_fn(resolved)
    except (
        RuntimeError,
        OSError,
        EOFError,
        TypeError,
        ValueError,
        AttributeError,
    ) as exc:
        return resolved, info, None, f"symbol_info_tick({resolved!r}) failed: {exc}"
    if tick is None:
        return (
            resolved,
            info,
            None,
            f"no tick for symbol {resolved!r}: {_last_error_text(client)}",
        )
    try:
        bid = float(getattr(tick, "bid", 0.0) or 0.0)
        ask = float(getattr(tick, "ask", 0.0) or 0.0)
    except (TypeError, ValueError) as exc:
        return resolved, info, None, f"invalid tick for {resolved!r}: {exc}"
    if bid <= 0 or ask <= 0:
        return (
            resolved,
            info,
            tick,
            f"invalid tick for {resolved!r}: bid={bid} ask={ask}",
        )
    return resolved, info, tick, ""


def _dry_run_trade_mode_problem(info) -> str:
    raw = getattr(info, "trade_mode", None)
    if raw is None:
        return "symbol trade_mode unavailable"
    try:
        trade_mode = int(raw)
    except (TypeError, ValueError):
        return f"invalid symbol trade_mode {raw!r}"
    if trade_mode == 0:
        return "symbol trading disabled (trade_mode=DISABLED)"
    if trade_mode == 2:
        return "symbol allows selling only (trade_mode=SHORTONLY)"
    if trade_mode == 3:
        return "symbol allows closing only (trade_mode=CLOSEONLY)"
    if trade_mode not in (1, 4):
        return f"symbol trade_mode={trade_mode} does not allow BUY orders"
    return ""


def _dry_run_symbol_check(client, requested: str, *, require_trade_mode: bool):
    name, info, tick, err = _resolve_dry_run_symbol(client, requested)
    if err:
        return (
            _dry_run_check("symbol_lookup", False, "fail", err),
            name or requested,
            None,
            None,
        )
    bid = float(getattr(tick, "bid", 0.0) or 0.0)
    ask = float(getattr(tick, "ask", 0.0) or 0.0)
    if require_trade_mode:
        problem = _dry_run_trade_mode_problem(info)
        if problem:
            return (
                _dry_run_check("symbol_lookup", False, "fail", f"{name}: {problem}"),
                name,
                info,
                tick,
            )
        trade_mode = getattr(info, "trade_mode", None)
        detail = f"{name}: bid={bid} ask={ask} trade_mode={trade_mode}"
    else:
        detail = f"{name}: bid={bid} ask={ask}"
    return _dry_run_check("symbol_lookup", True, "pass", detail), name, info, tick


def _dry_run_order_check(client, symbol: str, info, tick) -> dict:
    if info is None or tick is None:
        return _dry_run_check(
            "order_check_dry_run", False, "fail", "not run: symbol lookup failed"
        )
    try:
        volume = float(getattr(info, "volume_min", 0.0) or 0.0)
    except (TypeError, ValueError) as exc:
        return _dry_run_check(
            "order_check_dry_run",
            False,
            "fail",
            f"symbol {symbol!r} has invalid volume_min: {exc}",
        )
    if volume <= 0:
        return _dry_run_check(
            "order_check_dry_run",
            False,
            "fail",
            f"symbol {symbol!r} has invalid volume_min={volume}",
        )
    try:
        ask = float(getattr(tick, "ask", 0.0) or 0.0)
        request = {
            "action": TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": volume,
            "type": 0,
            "price": round_price(client, symbol, ask),
            "deviation": 20,
            "type_time": 0,
            "type_filling": resolve_filling_mode(client, symbol),
            "magic": 0,
            "comment": "hermes-quant-dry-run",
        }
    except (
        RuntimeError,
        OSError,
        EOFError,
        TypeError,
        ValueError,
        AttributeError,
    ) as exc:
        return _dry_run_check(
            "order_check_dry_run",
            False,
            "fail",
            f"could not build order_check request: {exc}",
        )
    check_fn = getattr(client, "order_check", None)
    if not callable(check_fn):
        return _dry_run_check(
            "order_check_dry_run",
            False,
            "fail",
            "order_check is unavailable on the MT5 client",
        )
    try:
        rpyc_conn = getattr(client, "_MetaTrader5__conn", None)
        is_mt5linux = getattr(type(client), "__module__", "").startswith("mt5linux")
        if (
            is_mt5linux
            and rpyc_conn is not None
            and callable(getattr(rpyc_conn, "eval", None))
        ):
            result = rpyc_conn.eval(f"mt5.order_check({request!r})")
        else:
            result = check_fn(request)
    except (
        RuntimeError,
        OSError,
        EOFError,
        TypeError,
        ValueError,
        AttributeError,
    ) as exc:
        return _dry_run_check(
            "order_check_dry_run", False, "fail", f"order_check failed: {exc}"
        )
    if result is None:
        return _dry_run_check(
            "order_check_dry_run",
            False,
            "fail",
            f"order_check returned None: {_last_error_text(client)}",
        )
    try:
        retcode = int(result.retcode)
    except (AttributeError, TypeError, ValueError) as exc:
        return _dry_run_check(
            "order_check_dry_run",
            False,
            "fail",
            f"order_check returned malformed result: {exc}",
        )
    comment = str(getattr(result, "comment", "") or "")
    detail = f"retcode={retcode} comment={comment}"
    if retcode in DRY_RUN_OK_RETCODES:
        return _dry_run_check(
            "order_check_dry_run", True, "pass", f"order_check accepted: {detail}"
        )
    if retcode == DRY_RUN_MARKET_CLOSED:
        return _dry_run_check(
            "order_check_dry_run",
            True,
            "warn",
            f"market closed ({detail}); terminal otherwise accepted the order check",
        )
    if retcode == DRY_RUN_TRADE_DISABLED:
        return _dry_run_check(
            "order_check_dry_run",
            False,
            "fail",
            f"trade disabled ({detail})",
        )
    if retcode == DRY_RUN_CLIENT_DISABLES_AT:
        return _dry_run_check(
            "order_check_dry_run",
            False,
            "fail",
            f"Algo Trading disabled by client ({detail})",
        )
    if retcode == DRY_RUN_SERVER_DISABLES_AT:
        return _dry_run_check(
            "order_check_dry_run",
            False,
            "fail",
            f"Algo Trading disabled by server ({detail})",
        )
    return _dry_run_check(
        "order_check_dry_run", False, "fail", f"order_check rejected ({detail})"
    )


def _merge_gui_checks(raw_checks) -> list[dict]:
    out: list[dict] = []
    if not isinstance(raw_checks, list):
        return out
    for item in raw_checks:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        ok = item.get("ok") is True
        status = str(item.get("status") or ("pass" if ok else "fail")).lower()
        if status not in ("pass", "fail", "warn", "skip"):
            status = "pass" if ok else "fail"
        out.append(_dry_run_check(name, ok, status, str(item.get("detail") or "")))
    return out


def _gui_dry_run_checks() -> list[dict]:
    _, _, gui_url = _current_mt5_target()
    url = f"{gui_url}/dry-run"
    timeout = max(0.05, float(GUI_TIMEOUT))
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode(errors="replace").strip()
        finally:
            try:
                exc.close()
            except OSError as close_exc:
                log_event("http_error_close_failed", error=str(close_exc))
        message = detail or f"HTTP {exc.code}"
        merged: list[dict] = []
        try:
            parsed_err = json.loads(detail) if detail else {}
        except json.JSONDecodeError:
            parsed_err = {}
        if isinstance(parsed_err, dict):
            message = str(parsed_err.get("error") or message)
            merged = _merge_gui_checks(parsed_err.get("checks"))
        return [
            _dry_run_check(
                "gui_agent_dry_run",
                False,
                "fail",
                f"gui-agent {gui_url} returned HTTP {exc.code}: {message}",
            ),
            *merged,
        ]
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return [
            _dry_run_check(
                "gui_agent_dry_run",
                False,
                "fail",
                f"gui-agent unreachable at {gui_url}: {exc}",
            )
        ]
    try:
        parsed = json.loads(body or b"{}")
    except json.JSONDecodeError as exc:
        return [
            _dry_run_check(
                "gui_agent_dry_run",
                False,
                "fail",
                f"gui-agent {gui_url} returned invalid JSON: {exc}",
            )
        ]
    if not isinstance(parsed, dict):
        return [
            _dry_run_check(
                "gui_agent_dry_run",
                False,
                "fail",
                f"gui-agent {gui_url} returned non-object JSON",
            )
        ]
    merged = _merge_gui_checks(parsed.get("checks"))
    failed = [check for check in merged if not check["ok"]]
    if parsed.get("ok") is True and not failed:
        detail = f"gui-agent {gui_url} ready"
        if merged:
            detail += f" ({len(merged)} checks passed)"
        return [
            _dry_run_check("gui_agent_dry_run", True, "pass", detail),
            *merged,
        ]
    engine_error = str(parsed.get("error") or "").strip()
    if not engine_error:
        engine_error = (
            "; ".join(f"{check['name']}: {check['detail']}" for check in failed)
            or "gui-agent reported not ready"
        )
    return [
        _dry_run_check(
            "gui_agent_dry_run",
            False,
            "fail",
            f"gui-agent {gui_url} failed: {engine_error}",
        ),
        *merged,
    ]


def _dry_run_normal(symbol: str, checked_at: str) -> dict:
    checks: list[dict] = []
    client, lock, conn_err = _dry_run_open_client()
    if client is None:
        checks.append(_dry_run_check("rpyc_connection", False, "fail", conn_err))
        return _finalize_dry_run("NORMAL", symbol, checks, checked_at)
    try:
        terminal, terminal_err = _dry_run_terminal_info(client)
        build = _dry_run_build(client, terminal)
        checks.append(
            _dry_run_check(
                "rpyc_connection",
                True,
                "pass",
                f"connected to MT5; build={build}",
            )
        )
        checks.append(
            _dry_run_account_check(client, terminal, terminal_err, require_expert=True)
        )
        checks.append(_dry_run_algo_check(terminal, terminal_err))
        symbol_check, resolved, info, tick = _dry_run_symbol_check(
            client, symbol, require_trade_mode=True
        )
        checks.append(symbol_check)
        if symbol_check["ok"]:
            checks.append(_dry_run_order_check(client, resolved, info, tick))
        else:
            checks.append(
                _dry_run_check(
                    "order_check_dry_run",
                    False,
                    "fail",
                    "not run: symbol lookup failed",
                )
            )
        return _finalize_dry_run("NORMAL", resolved or symbol, checks, checked_at)
    finally:
        _dry_run_close_client(client, lock)


def _dry_run_heretic(symbol: str, checked_at: str) -> dict:
    checks: list[dict] = []
    symbol_check: dict
    client, lock, conn_err = _dry_run_open_client()
    if client is None:
        checks.append(_dry_run_check("rpyc_connection", False, "fail", conn_err))
        checks.append(
            _dry_run_check(
                "account_session",
                False,
                "fail",
                "not run: rpyc connection failed",
            )
        )
        checks.append(
            _dry_run_check(
                "algo_trading", True, "skip", "Not required in HERETIC GUI mode"
            )
        )
        symbol_check = _dry_run_check(
            "symbol_lookup", False, "fail", "not run: rpyc connection failed"
        )
        resolved = symbol
    else:
        resolved = symbol
        try:
            terminal, terminal_err = _dry_run_terminal_info(client)
            build = _dry_run_build(client, terminal)
            checks.append(
                _dry_run_check(
                    "rpyc_connection",
                    True,
                    "pass",
                    f"connected to MT5; build={build}",
                )
            )
            checks.append(
                _dry_run_account_check(
                    client, terminal, terminal_err, require_expert=False
                )
            )
            checks.append(
                _dry_run_check(
                    "algo_trading", True, "skip", "Not required in HERETIC GUI mode"
                )
            )
            symbol_check, resolved, _, _ = _dry_run_symbol_check(
                client, symbol, require_trade_mode=False
            )
        finally:
            _dry_run_close_client(client, lock)
    checks.extend(_gui_dry_run_checks())
    checks.append(symbol_check)
    return _finalize_dry_run("HERETIC", resolved or symbol, checks, checked_at)


def dry_run_health(body: dict | None = None) -> dict:
    payload = body if isinstance(body, dict) else {}
    raw_mode = payload.get("mode")
    mode = (
        str(raw_mode).strip().upper()
        if raw_mode is not None and str(raw_mode).strip()
        else TRADING_MODE
    )
    if mode not in ("NORMAL", "HERETIC"):
        raise ValueError(f"invalid trading mode {raw_mode!r}")
    raw_symbol = payload.get("symbol")
    symbol = str(raw_symbol).strip() if raw_symbol is not None else ""
    checked_at = _dry_run_timestamp()
    if mode == "NORMAL":
        return _dry_run_normal(symbol, checked_at)
    return _dry_run_heretic(symbol, checked_at)


class Handler(BaseHTTPRequestHandler):
    server_version = "hermes-quant-bridge/0.2.0"

    def _json(self, status: int, payload) -> None:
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

    def _header_deadline(self) -> int | None:
        return _parse_deadline_header(self.headers)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        target_token = None
        try:
            target = _request_mt5_target(self.headers)
            if target is not None:
                target_token = _REQUEST_MT5_TARGET.set(target)
        except ValueError as exc:
            log_event("request_invalid", path=parsed.path, error=str(exc))
            self._json(
                400,
                {
                    "error": str(exc),
                    "code": "validation_error",
                    "submitted": False,
                },
            )
            return
        try:
            if parsed.path == "/healthz":
                try:
                    payload = health_probe()
                    self._json(200, payload)
                except (BridgeError, RuntimeError, OSError, EOFError) as exc:
                    log_event(
                        "health_failed",
                        error=str(exc),
                        code=getattr(exc, "code", "health_error"),
                    )
                    self._json(
                        503,
                        {
                            "status": "error",
                            "error": str(exc),
                            "code": getattr(exc, "code", "health_error"),
                        },
                    )
                return
            with _rpyc_lock():
                tz_offset_seconds, dst_zone = _request_broker_time(self.headers)
                client = None
                try:
                    client = connect()
                    if parsed.path == "/account":
                        self._json(200, account_payload(client))
                    elif parsed.path == "/bars":
                        include_forming = query.get("include_forming", "0").lower() in (
                            "1",
                            "true",
                            "yes",
                        )
                        raw_start_pos = query.get("start_pos", "")
                        start_pos = int(raw_start_pos) if raw_start_pos != "" else None
                        self._json(
                            200,
                            {
                                "bars": bars_payload(
                                    client,
                                    query.get("symbol", ""),
                                    query.get("timeframe", "M15"),
                                    int(query.get("count", "500")),
                                    include_forming=include_forming,
                                    start_pos=start_pos,
                                    tz_offset_seconds=tz_offset_seconds,
                                    dst_zone=dst_zone,
                                )
                            },
                        )
                    elif parsed.path == "/positions":
                        self._json(200, {"positions": positions_payload(client)})
                    elif parsed.path == "/tick":
                        self._json(
                            200,
                            tick_payload(
                                client,
                                query.get("name", ""),
                                tz_offset_seconds,
                                dst_zone,
                            ),
                        )
                    elif parsed.path == "/broker-clock":
                        self._json(
                            200,
                            broker_clock_payload(client, query.get("symbol", "")),
                        )
                    elif parsed.path == "/symbol":
                        self._json(200, symbol_payload(client, query.get("name", "")))
                    elif parsed.path == "/symbols":
                        self._json(200, {"symbols": symbols_payload(client)})
                    elif parsed.path == "/deals":
                        days = int(query.get("days", "7"))
                        self._json(
                            200,
                            {
                                "deals": deals_payload(
                                    client,
                                    days,
                                    tz_offset_seconds,
                                    dst_zone,
                                )
                            },
                        )
                    else:
                        self._json(404, {"error": "not found"})
                finally:
                    if client is not None:
                        close_rpyc(client)
        except (ValueError, KeyError, TypeError) as exc:
            log_event("request_invalid", path=parsed.path, error=str(exc))
            self._json(
                400,
                {
                    "error": str(exc),
                    "code": "validation_error",
                    "submitted": False,
                },
            )
        except BridgeError as exc:
            log_event(
                "request_failed",
                path=parsed.path,
                status=exc.http_status,
                error=str(exc),
                code=exc.code,
            )
            self._json(exc.http_status, exc.as_dict())
        except (RuntimeError, OSError, EOFError) as exc:
            log_event("request_failed", path=parsed.path, error=str(exc))
            self._json(
                503,
                {
                    "error": str(exc),
                    "code": "broker_unavailable",
                    "submitted": False,
                    "ambiguous": False,
                },
            )
        finally:
            if target_token is not None:
                _REQUEST_MT5_TARGET.reset(target_token)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        deadline_token = None
        operation_token = None
        target_token = None
        try:
            target = _request_mt5_target(self.headers)
            if target is not None:
                target_token = _REQUEST_MT5_TARGET.set(target)
            body = self._body()
            if path == "/health/dry-run":
                self._json(200, dry_run_health(body))
                return
            tz_offset_seconds, dst_zone = _request_broker_time(self.headers)
            trading_mode = _request_trading_mode(self.headers)
            deadline_ms = self._header_deadline()
            operation_id = self.headers.get(OPERATION_ID_HEADER) or uuid.uuid4().hex
            if path not in MUTATION_PATHS:
                self._json(404, {"error": "not found"})
                return
            deadline_token = _REQUEST_DEADLINE_MS.set(deadline_ms)
            operation_token = _REQUEST_OPERATION_ID.set(operation_id)
            if trading_mode == "HERETIC":
                session = _ClientSession()
                try:
                    if path == "/order":
                        result = order_payload_gui(session, body)
                    elif path == "/close":
                        result = close_payload_gui(
                            session, body, tz_offset_seconds, dst_zone
                        )
                    else:
                        result = modify_payload_gui(session, body)
                finally:
                    session.close()
                self._json(200, result)
                return
            lock_wait = max(0.05, float(GUI_LOCK_WAIT))
            if deadline_ms is not None:
                remaining = deadline_ms / 1000.0 - time.time()
                if remaining <= 0:
                    raise DefiniteRejection("deadline expired before submission")
                lock_wait = min(lock_wait, remaining)
            gui_lock = _gui_lock()
            if not gui_lock.acquire(timeout=max(0.01, lock_wait)):
                raise TransientFailure(
                    f"bridge mutation lock busy for {lock_wait:.2f}s"
                )
            session = None
            try:
                session = _ClientSession()
                if path == "/order":
                    result = order_payload(session, body)
                elif path == "/close":
                    result = close_payload(session, body)
                else:
                    result = modify_payload(session, body)
                self._json(200, result)
            finally:
                if session is not None:
                    session.close()
                gui_lock.release()
        except (ValueError, KeyError, TypeError) as exc:
            log_event("request_invalid", path=path, error=str(exc))
            self._json(
                400,
                {
                    "error": str(exc),
                    "code": "validation_error",
                    "submitted": False,
                },
            )
        except BridgeError as exc:
            log_event(
                "request_failed",
                path=path,
                status=exc.http_status,
                error=str(exc),
                code=exc.code,
                retcode=exc.retcode,
                comment=exc.comment,
                submitted=exc.submitted,
                ambiguous=exc.ambiguous,
            )
            self._json(exc.http_status, exc.as_dict())
        except (RuntimeError, OSError, EOFError) as exc:
            log_event("request_failed", path=path, error=str(exc))
            self._json(
                503,
                {
                    "error": str(exc),
                    "code": "broker_unavailable",
                    "submitted": False,
                    "ambiguous": False,
                },
            )
        finally:
            if deadline_token is not None:
                _REQUEST_DEADLINE_MS.reset(deadline_token)
            if operation_token is not None:
                _REQUEST_OPERATION_ID.reset(operation_token)
            if target_token is not None:
                _REQUEST_MT5_TARGET.reset(target_token)

    def log_message(self, fmt: str, *args: object) -> None:
        print(f"bridge: {fmt % args}", file=sys.stderr, flush=True)


def main() -> int:
    validate_timeouts()
    if TRADING_MODE not in ("NORMAL", "HERETIC"):
        raise SystemExit(f"bridge: invalid TRADING_MODE {TRADING_MODE!r}")
    port = int(os.environ.get("PORT", "8090"))
    print(f"bridge listening on :{port} mode={TRADING_MODE}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
