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
BRAIN_URL = os.environ.get("QUANT_BRAIN_URL", "http://brain:8081")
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


def mt5_state(params: dict | None = None) -> str:
    return json.dumps(_request("GET", "/api/state"))


def mt5_bars(params: dict) -> str:
    symbol = str(params.get("symbol", ""))
    timeframe = str(params.get("timeframe", "M15"))
    limit = int(params.get("limit", 10))
    payload = _request("GET", f"/api/bars?symbol={symbol}&timeframe={timeframe}&limit={limit}")
    bars = payload.get("bars", [])
    return json.dumps({"count": len(bars), "last": bars[-1] if bars else None, "error": payload.get("error")})


def mt5_place_order(params: dict) -> str:
    symbol = str(params.get("symbol", ""))
    side = str(params.get("side", ""))
    volume = float(params.get("volume", 0))
    risk_pct = float(params.get("risk_pct", 0.25))
    sl = float(params.get("sl", 0))
    tp = float(params.get("tp", 0))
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
        "sl": sl,
        "tp": tp,
    }
    return json.dumps(_request("POST", "/api/intents", intent))


def _brain_request(payload: dict) -> dict:
    request = urllib.request.Request(
        BRAIN_URL + "/backtest",
        data=json.dumps(payload).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return {"error": exc.read().decode(errors="replace"), "status": exc.code}
    except Exception as exc:  # noqa: BLE001 - tool output must stay a string
        return {"error": str(exc)}


def quant_backtest(params: dict) -> str:
    payload = {
        "symbol": str(params.get("symbol", "")),
        "timeframe": str(params.get("timeframe", "M15")),
        "family": str(params.get("family", "donchian-breakout")),
        "params": params.get("params") or {},
        "limit": int(params.get("limit", 1000)),
    }
    return json.dumps(_brain_request(payload))


def mt5_positions(params: dict | None = None) -> str:
    return json.dumps(_request("GET", "/api/positions"))


def mt5_gate(params: dict | None = None) -> str:
    return json.dumps(_request("GET", "/api/gate"))


def mt5_close(params: dict) -> str:
    ticket = str(params.get("ticket", ""))
    return json.dumps(_request("POST", f"/api/positions/{ticket}/close", {}))


def mt5_halt(params: dict | None = None) -> str:
    reason = str((params or {}).get("reason", "agent halt"))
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
        "Place an order through the control plane. Volume is computed from risk_pct and the "
        "stop distance, never taken from the caller. Rejected when live trading is disabled, "
        "the account is halted, a position is open, or the session is closed."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "symbol": {"type": "string"},
            "side": {"type": "string", "enum": ["buy", "sell"]},
            "volume": {"type": "number", "minimum": 0.01, "description": "Ignored: the control plane derives volume from risk and the stop."},
            "risk_pct": {"type": "number", "minimum": 0.01, "maximum": 2.0},
            "sl": {"type": "number", "description": "Absolute stop-loss price; required."},
            "tp": {"type": "number", "description": "Absolute take-profit price."},
        },
        "required": ["symbol", "side", "volume", "sl"],
    },
}

POSITIONS_SCHEMA = {
    "name": "mt5_positions",
    "description": "List open positions as the broker reports them, including ticket, symbol, volume and profit.",
    "parameters": {"type": "object", "properties": {}},
}

GATE_SCHEMA = {
    "name": "mt5_gate",
    "description": "Read the promotion-gate verdict: sample size, expectancy R, profit factor, drawdown and the reasons it fails.",
    "parameters": {"type": "object", "properties": {}},
}

CLOSE_SCHEMA = {
    "name": "mt5_close",
    "description": (
        "Close one open position by ticket and record the trade with its R multiple. "
        "Rejected when live trading is disabled or the ticket is unknown."
    ),
    "parameters": {
        "type": "object",
        "properties": {"ticket": {"type": "string", "description": "Broker position ticket"}},
        "required": ["ticket"],
    },
}

BACKTEST_SCHEMA = {
    "name": "quant_backtest",
    "description": (
        "Run an offline backtest on recorded bars and return full, in-sample and "
        "out-of-sample metrics. Read-only: it never places orders or creates workspaces."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "symbol": {"type": "string"},
            "timeframe": {"type": "string", "enum": ["M1", "M5", "M15", "H1", "H4"]},
            "family": {"type": "string", "enum": ["donchian-breakout", "mean-reversion", "scalp-momentum"]},
            "params": {"type": "object", "additionalProperties": {"type": "number"}},
            "limit": {"type": "integer", "minimum": 50, "maximum": 3000},
        },
        "required": ["symbol"],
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
    ctx.register_tool(name="mt5_positions", toolset="trading", schema=POSITIONS_SCHEMA, handler=mt5_positions)
    ctx.register_tool(name="quant_backtest", toolset="trading", schema=BACKTEST_SCHEMA, handler=quant_backtest)
    ctx.register_tool(name="mt5_gate", toolset="trading", schema=GATE_SCHEMA, handler=mt5_gate)
    ctx.register_tool(name="mt5_close", toolset="trading", schema=CLOSE_SCHEMA, handler=mt5_close)
    ctx.register_tool(name="mt5_halt", toolset="trading", schema=HALT_SCHEMA, handler=mt5_halt)