"""Brain service: liveness plus an on-demand backtest surface for the agent.

The backtest reads recorded bars from the control plane, applies the requested
strategy family with the live spread, and returns sample metrics. It never
writes orders or workspaces.
"""

import json
import math
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import core_client
from engine import Bar, Costs, run
from strategy import make_strategy

VERSION = "0.1.0"
FAMILIES = ("donchian-breakout", "mean-reversion", "scalp-momentum")


def summarize(result) -> dict:
    ratio = result.profit_factor
    return {
        "n": len(result.trades),
        "expectancy_r": round(result.expectancy_r, 4),
        "profit_factor": 999.0 if not math.isfinite(ratio) else round(ratio, 3),
        "win_rate": round(result.win_rate, 1),
        "max_drawdown_pct": round(result.max_drawdown_pct, 2),
    }


def backtest(payload: dict) -> dict:
    symbol = str(payload.get("symbol") or "")
    timeframe = str(payload.get("timeframe") or "M15")
    family = str(payload.get("family") or "donchian-breakout")
    params = payload.get("params") or {}
    limit = min(int(payload.get("limit") or 1000), 3000)
    if not symbol:
        raise ValueError("symbol is required")
    if family not in FAMILIES:
        raise ValueError(f"unknown family {family!r}")
    if not isinstance(params, dict):
        raise ValueError("params must be an object")
    rows = core_client.bars(symbol, timeframe, limit)
    if len(rows) < 50:
        raise ValueError(f"only {len(rows)} bars recorded")
    bars = [
        type("Bar", (), {
            "ts": int(r["ts"]), "open": float(r["open"]), "high": float(r["high"]),
            "low": float(r["low"]), "close": float(r["close"]),
        })()
        for r in rows
    ]
    try:
        tick = core_client.price(symbol)
        spread = max(0.0, float(tick["ask"]) - float(tick["bid"]))
    except Exception:  # noqa: BLE001 - missing tick only zeroes costs
        spread = 0.0
    result = run(bars, make_strategy(params, family), Costs(spread=spread))
    split = max(50, int(len(bars) * 0.7))
    train = run(bars[:split], make_strategy(params, family), Costs(spread=spread))
    test = run(bars[split:], make_strategy(params, family), Costs(spread=spread))
    return {
        "symbol": symbol, "timeframe": timeframe, "family": family, "params": params,
        "bars": len(bars), "spread": round(spread, 6),
        "metrics": summarize(result),
        "in_sample": summarize(train),
        "out_of_sample": summarize(test),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "hermes-quant-brain/" + VERSION

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        if self.path != "/healthz":
            self.send_error(404)
            return
        self._json(200, {"status": "ok", "service": "brain", "version": VERSION})

    def do_POST(self) -> None:  # noqa: N802 - stdlib naming
        if self.path != "/backtest":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
            self._json(200, backtest(payload))
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - surface upstream failures
            self._json(502, {"error": str(exc)})

    def log_message(self, *args: object) -> None:
        return


def main() -> int:
    if not os.environ.get("CORE_URL"):
        print("brain: CORE_URL is required", file=sys.stderr)
        return 1
    port = int(os.environ.get("PORT", "8081"))
    print(f"brain listening on :{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
