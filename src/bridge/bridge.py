"""HTTP bridge between the Go control plane and the MT5 RPyC server.

Only this process speaks RPyC. Core calls it over the compose network, so the
MT5 client stays in one place and the Go side has a typed JSON contract.
"""
from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from mt5linux import MetaTrader5

MT5_HOST = os.environ.get('MT5_HOST', 'mt5')
MT5_PORT = int(os.environ.get('MT5_PORT', '8001'))

TIMEFRAMES = {
    'M1': 1, 'M5': 5, 'M15': 15, 'H1': 16385, 'H4': 16388,
}


def connect() -> MetaTrader5:
    client = MetaTrader5(host=MT5_HOST, port=MT5_PORT)
    if not client.initialize():
        raise RuntimeError(f'initialize failed: {client.last_error()}')
    return client


def account_payload(client: MetaTrader5) -> dict:
    info = client.account_info()
    if info is None:
        raise RuntimeError('account_info returned None (no login?)')
    return {
        'login': info.login,
        'server': info.server,
        'currency': info.currency,
        'balance': float(info.balance),
        'equity': float(info.equity),
        'margin': float(info.margin),
        'margin_free': float(info.margin_free),
        'leverage': info.leverage,
        'margin_mode': info.margin_mode,
    }


def bars_payload(client: MetaTrader5, symbol: str, timeframe: str, count: int) -> list:
    tf = TIMEFRAMES.get(timeframe)
    if tf is None:
        raise ValueError(f'unsupported timeframe {timeframe!r}')
    if not client.symbol_select(symbol, True):
        raise ValueError(f'symbol {symbol!r} is not selectable')
    rates = client.copy_rates_from_pos(symbol, tf, 0, count)
    if rates is None:
        raise RuntimeError(f'copy_rates_from_pos failed: {client.last_error()}')
    return [
        {
            'ts': int(r['time']), 'open': float(r['open']), 'high': float(r['high']),
            'low': float(r['low']), 'close': float(r['close']),
            'volume': int(r['tick_volume']),
        }
        for r in rates
    ]


def positions_payload(client: MetaTrader5) -> list:
    rows = client.positions_get() or []
    return [
        {
            'ticket': int(p.ticket), 'symbol': p.symbol, 'type': int(p.type),
            'volume': float(p.volume), 'price_open': float(p.price_open),
            'price_current': float(p.price_current), 'profit': float(p.profit),
            'magic': int(p.magic), 'comment': p.comment,
        }
        for p in rows
    ]


def tick_payload(client: MetaTrader5, name: str) -> dict:
    tick = client.symbol_info_tick(name)
    if tick is None:
        raise ValueError(f"no tick for {name!r}")
    return {'symbol': name, 'bid': float(tick.bid), 'ask': float(tick.ask), 'time': int(tick.time)}


def symbol_payload(client: MetaTrader5, name: str) -> dict:
    info = client.symbol_info(name)
    if info is None:
        raise ValueError(f"symbol {name!r} not found")
    return {
        'name': info.name, 'description': info.description,
        'contract_size': float(info.trade_contract_size),
        'tick_size': float(info.trade_tick_size),
        'tick_value': float(info.trade_tick_value),
        'volume_min': float(info.volume_min),
        'volume_max': float(info.volume_max),
        'volume_step': float(info.volume_step),
        'digits': int(info.digits),
    }


def deals_payload(client: MetaTrader5, days: int) -> list:
    # mt5linux cannot pickle datetime arguments: serialize ISO strings and let
    # the remote interpreter construct them, which also avoids its missing
    # datetime import in the eval namespace.
    from datetime import datetime, timedelta
    end = datetime.now()
    start = end - timedelta(days=max(1, days))
    code = (
        "mt5.history_deals_get("
        "__import__('datetime').datetime.fromisoformat(%r), "
        "__import__('datetime').datetime.fromisoformat(%r))"
    ) % (start.isoformat(), end.isoformat())
    connection = getattr(client, '_MetaTrader5__conn')
    rows = connection.eval(code) or []
    return [
        {
            'ticket': int(d.ticket), 'order': int(d.order), 'symbol': d.symbol,
            'type': int(d.type), 'entry': int(d.entry), 'volume': float(d.volume),
            'price': float(d.price), 'profit': float(d.profit),
            'commission': float(d.commission), 'swap': float(d.swap),
            'position': int(d.position_id), 'time': int(d.time),
            'magic': int(d.magic), 'comment': d.comment,
        }
        for d in rows
    ]


class Handler(BaseHTTPRequestHandler):
    server_version = 'hermes-quant-bridge/0.1.0'

    def _json(self, status: int, payload) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get('Content-Length', '0'))
        return json.loads(self.rfile.read(length) or b'{}')

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        try:
            client = connect()
            if parsed.path == '/healthz':
                self._json(200, {'status': 'ok', 'service': 'bridge'})
            elif parsed.path == '/account':
                self._json(200, account_payload(client))
            elif parsed.path == '/bars':
                self._json(200, {'bars': bars_payload(
                    client,
                    query.get('symbol', ''),
                    query.get('timeframe', 'M15'),
                    int(query.get('count', '500')),
                )})
            elif parsed.path == '/positions':
                self._json(200, {'positions': positions_payload(client)})
            elif parsed.path == '/tick':
                self._json(200, tick_payload(client, query.get('name', '')))
            elif parsed.path == '/symbol':
                self._json(200, symbol_payload(client, query.get('name', '')))
            elif parsed.path == '/deals':
                days = int(query.get('days', '7'))
                self._json(200, {'deals': deals_payload(client, days)})
            else:
                self._json(404, {'error': 'not found'})
        except Exception as exc:  # noqa: BLE001 - the bridge reports every failure
            self._json(503, {'error': str(exc)})

    def do_POST(self) -> None:  # noqa: N802
        try:
            body = self._body()
            client = connect()
            if self.path == '/order':
                side = 0 if body['side'] == 'buy' else 1
                request = {
                    'action': 1, 'symbol': body['symbol'], 'volume': float(body['volume']),
                    'type': side, 'magic': int(body.get('magic', 0)),
                    'comment': body.get('comment', 'hermes-quant'),
                }
                if body.get('sl'):
                    request['sl'] = float(body['sl'])
                if body.get('tp'):
                    request['tp'] = float(body['tp'])
                result = client.order_send(request)
                if result is None:
                    raise RuntimeError(f'order_send returned None: {client.last_error()}')
                self._json(200, {
                    'retcode': int(result.retcode), 'ticket': int(result.order),
                    'price': float(result.price), 'comment': result.comment,
                })
            elif self.path == '/close':
                ticket = int(body['ticket'])
                rows = [p for p in (client.positions_get() or []) if int(p.ticket) == ticket]
                if not rows:
                    raise ValueError(f'position {ticket} not found')
                position = rows[0]
                request = {
                    'action': 1, 'position': ticket, 'symbol': position.symbol,
                    'volume': float(position.volume),
                    'type': 1 if int(position.type) == 0 else 0,
                    'magic': int(position.magic),
                }
                result = client.order_send(request)
                if result is None:
                    raise RuntimeError(f'close failed: {client.last_error()}')
                self._json(200, {'retcode': int(result.retcode), 'price': float(result.price)})
            else:
                self._json(404, {'error': 'not found'})
        except Exception as exc:  # noqa: BLE001
            self._json(400, {'error': str(exc)})

    def log_message(self, *args: object) -> None:
        return


def main() -> int:
    port = int(os.environ.get('PORT', '8090'))
    print(f'bridge listening on :{port}', flush=True)
    ThreadingHTTPServer(('0.0.0.0', port), Handler).serve_forever()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())