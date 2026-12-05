"""Trading tools for the Hermes agent.

Every tool goes through the Go control plane, never to MT5 directly, so risk
checks, the single-live-workspace invariant and the idempotency ledger apply to
agent actions exactly as they do to the strategy runner.

There is deliberately no resume tool: an agent can stop trading, only a human
can start it again.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

CORE_URL = os.environ.get("HERMES_QUANT_CORE_URL", "http://core:8080")
SESSION_ID = str(int(time.time()))


def _request(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(CORE_URL + path, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return {"error": exc.read().decode(errors="replace"), "status": exc.code}
    except Exception as exc:  # noqa: BLE001 - tool output must stay a string
        return {"error": str(exc)}


def mt5_state() -> str:
    return json.dumps(_request("GET", "/api/state"))


def mt5_bars(symbol: str, timeframe: str = "M15", limit: int = 10) -> str:
    payload = _request("GET", f"/api/bars?symbol={symbol}&timeframe={timeframe}&limit={limit}")
    bars = payload.get("bars", [])
    return json.dumps({"count": len(bars), "last": bars[-1] if bars else None, "error": payload.get("error")})


def mt5_place_order(symbol: str, side: str, volume: float, risk_pct: float = 0.25,
                    dry_run: bool = True) -> str:
    state = _request("GET", "/api/state")
    workspace = state.get("live_workspace_id", 0)
    if not workspace:
        return json.dumps({"error": "no live workspace"})
    if state.get("halted"):
        return json.dumps({"error": "account halted"})
    intent = {
        "workspace_id": workspace,
        "idem_key": f"agent-{SESSION_ID}-{int(time.time() * 1000)}",
        "symbol": symbol,
        "side": side,
        "volume": volume,
        "risk_pct": risk_pct,
        "dry_run": dry_run,
    }
    return json.dumps(_request("POST", "/api/intents", intent))


def mt5_halt(reason: str = "agent halt") -> str:
    return json.dumps(_request("POST", "/api/halt", {"reason": reason}))


STATE_SCHEMA = {
    "name": "mt5_state",
    "description": "Read the trading control plane state: halted flag, live workspace, equity, open positions and gate progress.",
    "parameters": {"type": "object", "properties": {}},
}

BARS_SCHEMA = {
    "name": "mt5_bars",
    "description": "Read the most recent recorded bars for a broker symbol from the control plane.",
    "parameters": {
        "type": "object",
        "properties": {
            "symbol": {"type": "string", "description": "Broker symbol, e.g. USTECm"},
            "timeframe": {"type": "string", "enum": ["M1", "M5", "M15", "H1", "H4"]},
            "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        },
        "required": ["symbol"],
    },
}

ORDER_SCHEMA = {
    "name": "mt5_place_order",
    "description": (
        "Place or simulate an order through the control plane. dry_run defaults to true and never "
        "reaches the broker. Live orders still pass the risk engine and are rejected when the "
        "account is halted, a position is open, or the session is closed."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "symbol": {"type": "string"},
            "side": {"type": "string", "enum": ["buy", "sell"]},
            "volume": {"type": "number", "minimum": 0.01},
            "risk_pct": {"type": "number", "minimum": 0.01, "maximum": 2.0},
            "dry_run": {"type": "boolean"},
        },
        "required": ["symbol", "side", "volume"],
    },
}

HALT_SCHEMA = {
    "name": "mt5_halt",
    "description": "Halt trading immediately and flatten open positions. There is no resume tool; a human resumes from the dashboard.",
    "parameters": {
        "type": "object",
        "properties": {"reason": {"type": "string"}},
    },
}


def register(ctx) -> None:
    ctx.register_tool(name="mt5_state", toolset="trading", schema=STATE_SCHEMA, handler=mt5_state)
    ctx.register_tool(name="mt5_bars", toolset="trading", schema=BARS_SCHEMA, handler=mt5_bars)
    ctx.register_tool(name="mt5_place_order", toolset="trading", schema=ORDER_SCHEMA, handler=mt5_place_order)
    ctx.register_tool(name="mt5_halt", toolset="trading", schema=HALT_SCHEMA, handler=mt5_halt)
