"""HTTP bridge between the Go control plane and the MT5 RPyC server.

Only this process speaks RPyC. Core calls it over the compose network, so the
MT5 client stays in one place and the Go side has a typed JSON contract.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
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
GUI_TIMEOUT = float(os.environ.get("GUI_TIMEOUT", "20"))
GUI_CONFIRM_TIMEOUT = float(os.environ.get("GUI_CONFIRM_TIMEOUT", "6"))
GUI_POLL_INTERVAL = float(os.environ.get("GUI_POLL_INTERVAL", "0.05"))
_RPYC_LOCK = threading.Lock()
FILLED_RETCODES = (10009, 10010)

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


def connect() -> MetaTrader5:
    client = MetaTrader5(host=MT5_HOST, port=MT5_PORT)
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


def round_price(client: MetaTrader5, symbol: str, value: float) -> float:
    """Snap a price to the symbol's tick_size and digits (0.0 stays 0.0)."""
    if value <= 0:
        return 0.0
    info = client.symbol_info(symbol)
    if info is None:
        return value
    tick_size = float(getattr(info, "trade_tick_size", 0.0) or 0.0)
    digits = int(getattr(info, "digits", 5) or 0)
    snapped = round(value / tick_size) * tick_size if tick_size > 0 else value
    return round(snapped, digits)


def _to_utc_epoch(
    raw_ts: int,
    offset_seconds: int | None = None,
    dst_zone: ZoneInfo | None = None,
) -> int:
    ts = int(raw_ts)
    if ts <= 0:
        return 0
    if offset_seconds is None:
        offset_seconds = BROKER_TZ_OFFSET_SECONDS
        dst_zone = _BROKER_DST_ZONE
    offset = int(offset_seconds)
    if dst_zone is not None:
        dst_utc = ts - (offset + 3600)
        dst = datetime.fromtimestamp(dst_utc, UTC).astimezone(dst_zone).dst()
        if dst is not None and dst.total_seconds() > 0:
            return dst_utc
    return ts - offset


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


def symbol_payload(client: MetaTrader5, name: str) -> dict:
    if not client.symbol_select(name, True):
        raise ValueError(f"symbol {name!r} is not selectable")
    info = client.symbol_info(name)
    if info is None:
        raise ValueError(f"symbol {name!r} not found")
    return {
        "name": info.name,
        "description": info.description,
        "contract_size": float(info.trade_contract_size),
        "tick_size": float(info.trade_tick_size),
        "tick_value": float(info.trade_tick_value),
        "volume_min": float(info.volume_min),
        "volume_max": float(info.volume_max),
        "volume_step": float(info.volume_step),
        "digits": int(info.digits),
        "filling_mode": int(getattr(info, "filling_mode", 0) or 0),
        "swap_long": float(getattr(info, "swap_long", 0.0) or 0.0),
        "swap_short": float(getattr(info, "swap_short", 0.0) or 0.0),
    }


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


def order_payload(client: MetaTrader5, body: dict) -> dict:
    symbol = body["symbol"]
    if not client.symbol_select(symbol, True):
        raise ValueError(f"symbol {symbol!r} is not selectable")
    side_str = body["side"]
    if side_str not in ("buy", "sell"):
        raise ValueError(f"invalid side {side_str!r}")
    side = 0 if side_str == "buy" else 1
    tick = client.symbol_info_tick(symbol)
    if tick is None:
        raise ValueError(f"no tick for {symbol!r}")
    price = float(tick.ask) if side == 0 else float(tick.bid)
    if price <= 0:
        raise ValueError(f"invalid tick price for {symbol!r}: {price}")
    request = {
        "action": TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": float(body["volume"]),
        "type": side,
        "price": round_price(client, symbol, price),
        "deviation": int(body.get("deviation", 20)),
        "type_filling": resolve_filling_mode(client, symbol),
        "magic": int(body.get("magic", 0)),
        "comment": body.get("comment", "hermes-quant"),
    }
    if body.get("sl"):
        request["sl"] = round_price(client, symbol, float(body["sl"]))
    if body.get("tp"):
        request["tp"] = round_price(client, symbol, float(body["tp"]))
    result = client.order_send(request)
    if result is None:
        raise RuntimeError(f"order_send returned None: {client.last_error()}")
    return {
        "retcode": int(result.retcode),
        "ticket": int(result.order),
        "price": float(result.price),
        "comment": result.comment,
    }


def close_payload(client: MetaTrader5, body: dict) -> dict:
    ticket = int(body["ticket"])
    all_positions = client.positions_get()
    if all_positions is None:
        raise RuntimeError(f"positions_get returned None: {client.last_error()}")
    rows = [p for p in all_positions if int(p.ticket) == ticket]
    if not rows:
        raise ValueError(f"position {ticket} not found")
    position = rows[0]
    if not client.symbol_select(position.symbol, True):
        raise ValueError(f"symbol {position.symbol!r} is not selectable")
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
        "volume": float(position.volume),
        "type": close_side,
        "price": round_price(client, position.symbol, price),
        "deviation": int(body.get("deviation", 20)),
        "type_filling": resolve_filling_mode(client, position.symbol),
        "magic": int(position.magic),
    }
    result = client.order_send(request)
    if result is None:
        raise RuntimeError(f"close failed: {client.last_error()}")
    retcode = int(result.retcode)
    if retcode not in FILLED_RETCODES:
        raise RuntimeError(
            f"close rejected: retcode={retcode} comment={getattr(result, 'comment', '')}"
        )
    fill_price = float(result.price)
    if fill_price <= 0:
        fill_price = request["price"]
    return {"retcode": retcode, "price": fill_price}


def modify_payload(client: MetaTrader5, body: dict) -> dict:
    ticket = int(body["ticket"])
    all_positions = client.positions_get()
    if all_positions is None:
        raise RuntimeError(f"positions_get returned None: {client.last_error()}")
    rows = [p for p in all_positions if int(p.ticket) == ticket]
    if not rows:
        raise ValueError(f"position {ticket} not found")
    position = rows[0]
    if "sl" not in body and "tp" not in body:
        raise ValueError("sl or tp required")
    sl = (
        round_price(client, position.symbol, float(body["sl"]))
        if body.get("sl") is not None
        else float(getattr(position, "sl", 0.0) or 0.0)
    )
    tp = (
        round_price(client, position.symbol, float(body["tp"]))
        if body.get("tp") is not None
        else float(getattr(position, "tp", 0.0) or 0.0)
    )
    request = {
        "action": TRADE_ACTION_SLTP,
        "position": ticket,
        "symbol": position.symbol,
        "sl": sl,
        "tp": tp,
    }
    result = client.order_send(request)
    if result is None:
        raise RuntimeError(f"modify failed: {client.last_error()}")
    return {
        "retcode": int(result.retcode),
        "sl": sl,
        "tp": tp,
        "comment": getattr(result, "comment", ""),
    }


def _gui_call(
    path: str, payload: dict | None = None, timeout: float | None = None
) -> dict:
    url = f"{GUI_AGENT_URL}{path}"
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        url,
        data=data,
        method="GET" if payload is None else "POST",
        headers={"Content-Type": "application/json"} if data is not None else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout or GUI_TIMEOUT) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace").strip()
        raise RuntimeError(f"gui agent {path}: HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise RuntimeError(f"gui agent {path}: {exc}") from exc
    try:
        out = json.loads(body or b"{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"gui agent {path}: invalid JSON response") from exc
    if out.get("ok") is not True:
        raise RuntimeError(f"gui agent {path}: {out.get('error', 'request failed')}")
    return out


def _decimal_places(step: float) -> int:
    if step <= 0:
        return 8
    text = f"{step:.10f}".rstrip("0")
    if text.endswith("."):
        return 0
    return len(text.split(".", 1)[1])


def _format_volume(volume: float, step: float) -> str:
    if step > 0 and abs(volume / step - round(volume / step)) > 1e-6:
        raise ValueError(f"volume {volume} is not a multiple of volume_step {step}")
    places = _decimal_places(step)
    return f"{volume:.{places}f}"


def _symbol_info(client: MetaTrader5, symbol: str):
    info = client.symbol_info(symbol)
    if info is None:
        raise ValueError(f"symbol {symbol!r} not found")
    return info


def _tick_tolerance(info, digits: int) -> float:
    tick = float(getattr(info, "trade_tick_size", 0.0) or 0.0)
    if tick <= 0:
        tick = 10 ** (-digits)
    return tick * 1.01


def _wait_for_position(
    client: MetaTrader5,
    before: dict[int, object],
    symbol: str,
    side: str,
    volume: float,
    sl: float,
    tp: float,
    info,
) -> object:
    digits = int(getattr(info, "digits", 2) or 2)
    step = float(getattr(info, "volume_step", 0.0) or 0.0)
    vol_tol = (step * 1.01) if step > 0 else 1e-8
    price_tol = _tick_tolerance(info, digits)
    expected_type = 0 if side == "buy" else 1
    deadline = time.monotonic() + GUI_CONFIRM_TIMEOUT
    while time.monotonic() < deadline:
        rows = client.positions_get()
        if rows is None:
            raise RuntimeError(f"positions_get returned None: {client.last_error()}")
        current = {int(p.ticket): p for p in rows}
        for ticket, position in current.items():
            if str(position.symbol) != symbol:
                continue
            if int(getattr(position, "type", -1)) != expected_type:
                continue
            magic = getattr(position, "magic", None)
            if magic is not None and int(magic) != 0:
                continue
            if ticket in before:
                expected_volume = float(before[ticket].volume) + volume
            else:
                expected_volume = volume
            if abs(float(position.volume) - expected_volume) > vol_tol:
                continue
            if abs(float(getattr(position, "sl", 0.0) or 0.0) - sl) > price_tol:
                continue
            if abs(float(getattr(position, "tp", 0.0) or 0.0) - tp) > price_tol:
                continue
            return position
        time.sleep(GUI_POLL_INTERVAL)
    raise RuntimeError(
        "gui order not confirmed within "
        f"{GUI_CONFIRM_TIMEOUT}s: symbol={symbol} side={side} volume={volume} sl={sl} tp={tp}"
    )


def order_payload_gui(client: MetaTrader5, body: dict) -> dict:
    symbol = str(body["symbol"])
    side_str = body["side"]
    if side_str not in ("buy", "sell"):
        raise ValueError(f"invalid side {side_str!r}")
    volume = float(body["volume"])
    if volume <= 0:
        raise ValueError("volume must be > 0")
    if not client.symbol_select(symbol, True):
        raise ValueError(f"symbol {symbol!r} is not selectable")
    info = _symbol_info(client, symbol)
    digits = int(getattr(info, "digits", 2) or 2)
    step = float(getattr(info, "volume_step", 0.0) or 0.0)
    sl = round_price(client, symbol, float(body.get("sl") or 0.0))
    tp = round_price(client, symbol, float(body.get("tp") or 0.0))
    rows = client.positions_get()
    if rows is None:
        raise RuntimeError(f"positions_get returned None: {client.last_error()}")
    before = {int(p.ticket): p for p in rows}
    gui = _gui_call(
        "/order",
        {
            "symbol": symbol,
            "side": side_str,
            "volume": _format_volume(volume, step),
            "sl": f"{sl:.{digits}f}",
            "tp": f"{tp:.{digits}f}",
            "expected_volume": volume,
            "expected_sl": sl,
            "expected_tp": tp,
        },
    )
    position = _wait_for_position(
        client, before, symbol, side_str, volume, sl, tp, info
    )
    print(
        f"bridge: heretic order {symbol} {side_str} gui_ms={gui.get('latency_ms')}",
        flush=True,
    )
    return {
        "retcode": 10009,
        "ticket": int(position.ticket),
        "price": float(position.price_open),
        "comment": "gui",
    }


def _close_deal_price(
    client: MetaTrader5,
    ticket: int,
    tz_offset_seconds: int | None = None,
    dst_zone: ZoneInfo | None = None,
) -> float:
    deadline = time.monotonic() + GUI_CONFIRM_TIMEOUT
    while True:
        deals = deals_payload(client, 1, tz_offset_seconds, dst_zone)
        matching = [
            deal
            for deal in deals
            if int(deal.get("position", 0)) == ticket
            and int(deal.get("entry", 0)) == 1
            and float(deal.get("price", 0.0)) > 0
        ]
        if matching:
            latest = max(
                matching,
                key=lambda deal: (int(deal.get("time", 0)), int(deal.get("ticket", 0))),
            )
            return float(latest["price"])
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"gui close filled but closing deal for ticket {ticket} was not found"
            )
        time.sleep(GUI_POLL_INTERVAL)


def close_payload_gui(
    client: MetaTrader5,
    body: dict,
    tz_offset_seconds: int | None = None,
    dst_zone: ZoneInfo | None = None,
) -> dict:
    ticket = int(body["ticket"])
    rows = client.positions_get()
    if rows is None:
        raise RuntimeError(f"positions_get returned None: {client.last_error()}")
    matches = [p for p in rows if int(p.ticket) == ticket]
    if not matches:
        raise ValueError(f"position {ticket} not found")
    position = matches[0]
    volume = float(position.volume)
    info = client.symbol_info(position.symbol)
    if info is None:
        raise ValueError(f"symbol {position.symbol!r} not found")
    step = float(getattr(info, "volume_step", 0.0) or 0.0)
    gui = _gui_call(
        "/close",
        {
            "ticket": ticket,
            "volume": _format_volume(volume, step),
            "expected_volume": volume,
        },
    )
    deadline = time.monotonic() + GUI_CONFIRM_TIMEOUT
    while time.monotonic() < deadline:
        current = client.positions_get()
        if current is None:
            raise RuntimeError(f"positions_get returned None: {client.last_error()}")
        if not any(int(p.ticket) == ticket for p in current):
            price = _close_deal_price(client, ticket, tz_offset_seconds, dst_zone)
            print(
                f"bridge: heretic close {ticket} gui_ms={gui.get('latency_ms')}",
                flush=True,
            )
            return {"retcode": 10009, "price": price}
        time.sleep(GUI_POLL_INTERVAL)
    raise RuntimeError(
        f"gui close not confirmed within {GUI_CONFIRM_TIMEOUT}s for ticket {ticket}"
    )


def modify_payload_gui(client: MetaTrader5, body: dict) -> dict:
    ticket = int(body["ticket"])
    if "sl" not in body and "tp" not in body:
        raise ValueError("sl or tp required")
    rows = client.positions_get()
    if rows is None:
        raise RuntimeError(f"positions_get returned None: {client.last_error()}")
    matches = [p for p in rows if int(p.ticket) == ticket]
    if not matches:
        raise ValueError(f"position {ticket} not found")
    position = matches[0]
    symbol = position.symbol
    info = client.symbol_info(symbol)
    if info is None:
        raise ValueError(f"symbol {symbol!r} not found")
    digits = int(getattr(info, "digits", 2) or 2)
    current_sl = float(getattr(position, "sl", 0.0) or 0.0)
    current_tp = float(getattr(position, "tp", 0.0) or 0.0)
    sl = (
        round_price(client, symbol, float(body["sl"]))
        if body.get("sl") is not None
        else current_sl
    )
    tp = (
        round_price(client, symbol, float(body["tp"]))
        if body.get("tp") is not None
        else current_tp
    )
    gui = _gui_call(
        "/modify",
        {
            "ticket": ticket,
            "sl": f"{sl:.{digits}f}",
            "tp": f"{tp:.{digits}f}",
            "expected_sl": sl,
            "expected_tp": tp,
            "current_sl": round(current_sl, digits),
            "current_tp": round(current_tp, digits),
            "current_sl_text": f"{round(current_sl, digits):.{digits}f}",
            "current_tp_text": f"{round(current_tp, digits):.{digits}f}",
        },
    )
    price_tol = _tick_tolerance(info, digits)
    deadline = time.monotonic() + GUI_CONFIRM_TIMEOUT
    while time.monotonic() < deadline:
        current = client.positions_get()
        if current is None:
            raise RuntimeError(f"positions_get returned None: {client.last_error()}")
        updated = next((p for p in current if int(p.ticket) == ticket), None)
        if updated is not None:
            sl_ok = abs(float(getattr(updated, "sl", 0.0) or 0.0) - sl) <= price_tol
            tp_ok = abs(float(getattr(updated, "tp", 0.0) or 0.0) - tp) <= price_tol
            if sl_ok and tp_ok:
                print(
                    f"bridge: heretic modify {ticket} gui_ms={gui.get('latency_ms')}",
                    flush=True,
                )
                return {"retcode": 10009, "sl": sl, "tp": tp, "comment": "gui"}
        time.sleep(GUI_POLL_INTERVAL)
    raise RuntimeError(
        f"gui modify not confirmed within {GUI_CONFIRM_TIMEOUT}s for ticket {ticket}"
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "hermes-quant-bridge/0.1.0"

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
        return json.loads(self.rfile.read(length) or b"{}")

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        if parsed.path == "/healthz":
            try:
                if TRADING_MODE == "HERETIC":
                    _gui_call("/healthz", timeout=3.0)
                    acquired = _RPYC_LOCK.acquire(timeout=0.5)
                else:
                    acquired = _RPYC_LOCK.acquire()
                if acquired:
                    client = None
                    try:
                        client = connect()
                    finally:
                        if client is not None:
                            close_rpyc(client)
                        _RPYC_LOCK.release()
                self._json(
                    200,
                    {
                        "status": "ok",
                        "service": "bridge",
                        "trading_mode": TRADING_MODE,
                    },
                )
            except (
                ValueError,
                KeyError,
                TypeError,
                RuntimeError,
                OSError,
                EOFError,
            ) as exc:
                self._json(503, {"status": "error", "error": str(exc)})
            return
        with _RPYC_LOCK:
            client = None
            try:
                tz_offset_seconds, dst_zone = _request_broker_time(self.headers)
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
                        200, broker_clock_payload(client, query.get("symbol", ""))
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
                                client, days, tz_offset_seconds, dst_zone
                            )
                        },
                    )
                else:
                    self._json(404, {"error": "not found"})
            except (ValueError, KeyError, TypeError) as exc:
                self._json(400, {"error": str(exc)})
            except (RuntimeError, OSError, EOFError) as exc:
                self._json(503, {"error": str(exc)})
            finally:
                if client is not None:
                    close_rpyc(client)

    def do_POST(self) -> None:
        with _RPYC_LOCK:
            client = None
            try:
                body = self._body()
                tz_offset_seconds, dst_zone = _request_broker_time(self.headers)
                trading_mode = _request_trading_mode(self.headers)
                client = connect()
                if self.path == "/order":
                    if trading_mode == "HERETIC":
                        self._json(200, order_payload_gui(client, body))
                    else:
                        self._json(200, order_payload(client, body))
                elif self.path == "/close":
                    if trading_mode == "HERETIC":
                        self._json(
                            200,
                            close_payload_gui(
                                client, body, tz_offset_seconds, dst_zone
                            ),
                        )
                    else:
                        self._json(200, close_payload(client, body))
                elif self.path == "/modify":
                    if trading_mode == "HERETIC":
                        self._json(200, modify_payload_gui(client, body))
                    else:
                        self._json(200, modify_payload(client, body))
                else:
                    self._json(404, {"error": "not found"})
            except (
                ValueError,
                KeyError,
                TypeError,
                json.JSONDecodeError,
            ) as exc:
                self._json(400, {"error": str(exc)})
            except (RuntimeError, OSError, EOFError) as exc:
                self._json(503, {"error": str(exc)})
            finally:
                if client is not None:
                    close_rpyc(client)

    def log_message(self, *args: object) -> None:
        return


def main() -> int:
    if TRADING_MODE not in ("NORMAL", "HERETIC"):
        raise SystemExit(f"bridge: invalid TRADING_MODE {TRADING_MODE!r}")
    port = int(os.environ.get("PORT", "8090"))
    print(f"bridge listening on :{port} mode={TRADING_MODE}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
