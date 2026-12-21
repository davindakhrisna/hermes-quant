"""HTTP bridge between the Go control plane and the MT5 RPyC server.

Only this process speaks RPyC. Core calls it over the compose network, so the
MT5 client stays in one place and the Go side has a typed JSON contract.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from mt5linux import MetaTrader5

MT5_HOST = os.environ.get("MT5_HOST", "mt5")
MT5_PORT = int(os.environ.get("MT5_PORT", "8001"))
BROKER_TZ_OFFSET_SECONDS = int(os.environ.get("BROKER_TZ_OFFSET_SECONDS", "0"))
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


def _to_utc_epoch(raw_ts: int) -> int:
    ts = int(raw_ts)
    if ts <= 0:
        return 0
    return ts - BROKER_TZ_OFFSET_SECONDS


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
            "ts": _to_utc_epoch(int(r["time"])),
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


def tick_payload(client: MetaTrader5, name: str) -> dict:
    if not client.symbol_select(name, True):
        raise ValueError(f"symbol {name!r} is not selectable")
    tick = client.symbol_info_tick(name)
    if tick is None:
        raise ValueError(f"no tick for {name!r}")
    return {
        "symbol": name,
        "bid": float(tick.bid),
        "ask": float(tick.ask),
        "time": _to_utc_epoch(int(tick.time)),
    }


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


def deals_payload(client: MetaTrader5, days: int) -> list:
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
            "time": _to_utc_epoch(int(d.time)),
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
        with _RPYC_LOCK:
            client = None
            try:
                client = connect()
                if parsed.path == "/healthz":
                    self._json(200, {"status": "ok", "service": "bridge"})
                elif parsed.path == "/account":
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
                            )
                        },
                    )
                elif parsed.path == "/positions":
                    self._json(200, {"positions": positions_payload(client)})
                elif parsed.path == "/tick":
                    self._json(200, tick_payload(client, query.get("name", "")))
                elif parsed.path == "/symbol":
                    self._json(200, symbol_payload(client, query.get("name", "")))
                elif parsed.path == "/symbols":
                    self._json(200, {"symbols": symbols_payload(client)})
                elif parsed.path == "/deals":
                    days = int(query.get("days", "7"))
                    self._json(200, {"deals": deals_payload(client, days)})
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
                client = connect()
                if self.path == "/order":
                    self._json(200, order_payload(client, body))
                elif self.path == "/close":
                    self._json(200, close_payload(client, body))
                elif self.path == "/modify":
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
    port = int(os.environ.get("PORT", "8090"))
    print(f"bridge listening on :{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
