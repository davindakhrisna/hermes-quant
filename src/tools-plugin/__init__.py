"""Autonomous quant research & RSI tools plugin for the Hermes agent.

Authority ceiling (enforced by omission and by the Go control plane):
- READ all account state, live workspace config, compact market/VSI snapshots,
  live-scoped trades, postmortems, macro bias, and Hybrid RAG Knowledge Cards.
- COMPUTE 5-fixture synthetic validation + Walk-Forward (WFO) backtests.
- WRITE structured Knowledge Cards (Evidence Contract enforced in code),
  validated draft workspaces (WFO + Risk-Auditor gate enforced in brain),
  and emergency account halts.
- NEVER places discretionary orders, NEVER closes positions, NEVER resumes halts,
  NEVER edits guardrails, and NEVER activates workspaces.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

CORE_URL = os.environ.get("HERMES_QUANT_CORE_URL", "http://core:8080")
BRAIN_URL = os.environ.get("QUANT_BRAIN_URL", "http://brain:8081")

ALL_FAMILIES = [
    "donchian-breakout",
    "mean-reversion",
    "scalp-momentum",
    "dv-zscore-regime",
    "htf-trend-pullback",
    "technical-basic",
    "weekly-sniper",
    "session-vwap",
]
ALL_TIMEFRAMES = ["M1", "M5", "M15", "M30", "H1", "H4", "D1"]
USD_INSTRUMENTS = ["BTCUSD", "USTEC", "XAUUSD"]


def _http_json(
    base: str,
    method: str,
    path: str,
    body: dict | None = None,
    timeout: float = 10.0,
) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(base.rstrip("/") + path, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode(errors="replace")
        parsed = None
        if raw.strip():
            try:
                loaded = json.loads(raw)
                if isinstance(loaded, dict):
                    parsed = loaded
            except (TypeError, ValueError):
                parsed = None
        result = dict(parsed) if parsed is not None else {}
        if parsed is not None:
            detail = parsed.get("error") or parsed.get("reason") or raw or str(exc)
        else:
            detail = raw.strip() or str(exc)
        result["error"] = detail if isinstance(detail, str) else json.dumps(detail)
        result["status"] = exc.code
        return result
    except (OSError, ValueError, RuntimeError, urllib.error.URLError) as exc:
        return {"error": str(exc)}


def _core(method: str, path: str, body: dict | None = None) -> dict:
    return _http_json(CORE_URL, method, path, body=body, timeout=10.0)


def _brain(
    method: str, path: str, body: dict | None = None, timeout: float = 120.0
) -> dict:
    return _http_json(BRAIN_URL, method, path, body=body, timeout=timeout)


def quant_state(params: dict | None = None) -> str:
    return json.dumps(_core("GET", "/api/state"))


def quant_workspace_live(params: dict | None = None) -> str:
    return json.dumps(_core("GET", "/api/workspace"))


def quant_workspaces(params: dict | None = None) -> str:
    return json.dumps(_core("GET", "/api/workspaces"))


def _opt_int(params: dict | None, key: str, default: int) -> int:
    val = (params or {}).get(key)
    if val is None or val == "":
        return default
    return int(val)


def quant_market_snapshot(params: dict) -> str:
    symbol = urllib.parse.quote(str(params.get("symbol", "")).strip(), safe="")
    timeframe = str(params.get("timeframe", "M15")).strip().upper() or "M15"
    limit = min(max(_opt_int(params, "limit", 200), 50), 500)
    return json.dumps(
        _brain(
            "GET",
            f"/market/snapshot?symbol={symbol}"
            f"&timeframe={urllib.parse.quote(timeframe)}&limit={limit}",
            timeout=20.0,
        )
    )


def quant_gate(params: dict | None = None) -> str:
    return json.dumps(_core("GET", "/api/gate"))


def quant_trades(params: dict | None = None) -> str:
    p = params or {}
    limit = min(max(_opt_int(p, "limit", 50), 1), 500)
    scope = str(p.get("scope") or "live")
    suffix = f"&scope={urllib.parse.quote(scope)}" if scope else ""
    return json.dumps(_core("GET", f"/api/trades?limit={limit}{suffix}"))


def quant_postmortems(params: dict | None = None) -> str:
    limit = min(max(_opt_int(params, "limit", 50), 1), 200)
    return json.dumps(_core("GET", f"/api/postmortems?limit={limit}"))


def quant_macro_bias(params: dict | None = None) -> str:
    instrument = urllib.parse.quote(
        str((params or {}).get("instrument", "BTCUSD")).upper()
    )
    return json.dumps(
        _brain("GET", f"/macro/bias?instrument={instrument}", timeout=10.0)
    )


def quant_rag_search(params: dict) -> str:
    payload = {
        "query": str(params.get("query", "")),
        "tickers": params.get("tickers") or [],
        "card_types": params.get("card_types") or [],
        "published_after": params.get("published_after") or "",
        "limit": min(max(_opt_int(params, "limit", 8), 1), 20),
        "detail": str(params.get("detail", "summary")),
    }
    return json.dumps(_brain("POST", "/rag/search", payload, timeout=15.0))


def quant_rag_get(params: dict) -> str:
    card_id = urllib.parse.quote(str(params.get("card_id", "")), safe="")
    return json.dumps(_brain("GET", f"/rag/card?id={card_id}", timeout=10.0))


def quant_rag_ingest(params: dict) -> str:
    return json.dumps(_brain("POST", "/rag/ingest", dict(params or {}), timeout=15.0))


def quant_rag_retract(params: dict) -> str:
    return json.dumps(_brain("POST", "/rag/retract", dict(params or {}), timeout=15.0))


def quant_backtest_wfo(params: dict) -> str:
    payload = {
        "symbol": str(params.get("symbol", "")).strip(),
        "timeframe": str(params.get("timeframe", "M15")).strip().upper() or "M15",
        "family": str(params.get("family", "donchian-breakout")).strip().lower(),
        "params": params.get("params") or {},
        "folds": _opt_int(params, "folds", 4),
        "n_trials": _opt_int(params, "n_trials", 1),
        "limit": min(max(_opt_int(params, "limit", 30000), 160), 60000),
    }
    if params.get("workspace_id") not in (None, ""):
        payload["workspace_id"] = _opt_int(params, "workspace_id", 0)
    if params.get("instrument"):
        payload["instrument"] = str(params["instrument"]).strip().upper()
    for key in ("session_start_utc", "session_end_utc"):
        if params.get(key) not in (None, ""):
            payload[key] = str(params[key])
    return json.dumps(_brain("POST", "/backtest/wfo", payload, timeout=120.0))


def quant_rsi_pending(params: dict | None = None) -> str:
    min_sample = _opt_int(params, "min_sample", 15)
    return json.dumps(
        _brain("GET", f"/rsi/pending?min_sample={min_sample}", timeout=20.0)
    )


def quant_propose_draft(params: dict) -> str:
    payload = dict(params or {})
    if "family" in payload and payload["family"] is not None:
        payload["family"] = str(payload["family"]).strip().lower()
    if "timeframe" in payload and payload["timeframe"] is not None:
        payload["timeframe"] = str(payload["timeframe"]).strip().upper()
    if "symbol" in payload and payload["symbol"] is not None:
        payload["symbol"] = str(payload["symbol"]).strip()
    if "instrument" in payload and payload["instrument"] is not None:
        payload["instrument"] = str(payload["instrument"]).strip().upper()
    return json.dumps(_brain("POST", "/rsi/propose-draft", payload, timeout=120.0))


def mt5_positions(params: dict | None = None) -> str:
    return json.dumps(_core("GET", "/api/positions"))


def mt5_halt(params: dict | None = None) -> str:
    reason = str((params or {}).get("reason", "hermes-agent emergency halt"))
    return json.dumps(
        _core("POST", "/api/halt", {"reason": reason, "source": "hermes-agent"})
    )


TOOL_SPECS = [
    (
        "quant_state",
        quant_state,
        {
            "name": "quant_state",
            "description": "Read trading control-plane state: halted flag, live_workspace_id, equity, day_pnl, open_positions, and gate progress.",
            "parameters": {"type": "object", "properties": {}},
        },
    ),
    (
        "quant_workspace_live",
        quant_workspace_live,
        {
            "name": "quant_workspace_live",
            "description": "Read the immutable configuration of the active live workspace (instrument, symbol, timeframe, session UTC, strategy_family, StrategySpec params, targets, daily_dd_pct).",
            "parameters": {"type": "object", "properties": {}},
        },
    ),
    (
        "quant_workspaces",
        quant_workspaces,
        {
            "name": "quant_workspaces",
            "description": "List all draft, live, and archived workspaces with status, family, symbol, timeframe, and creator.",
            "parameters": {"type": "object", "properties": {}},
        },
    ),
    (
        "quant_market_snapshot",
        quant_market_snapshot,
        {
            "name": "quant_market_snapshot",
            "description": "Read a compact market & regime snapshot: live bid/ask/spread, spread_to_atr, symbol_info, latest 5 closed candles, ATR, EMA20/50/200, DV-ZScore + VSI 4-regime, and KDAS Anchored VWAP.",
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": "Broker symbol from /api/canonical-symbols (e.g. NDX100, XAUUSD, BTCUSD)",
                    },
                    "timeframe": {"type": "string", "enum": ALL_TIMEFRAMES},
                    "limit": {"type": "integer", "minimum": 50, "maximum": 500},
                },
                "required": ["symbol"],
            },
        },
    ),
    (
        "quant_gate",
        quant_gate,
        {
            "name": "quant_gate",
            "description": "Read the R-multiple evaluation gate verdict for the live workspace (sample size, expectancy R, profit factor, max DD in R, last-50 R).",
            "parameters": {"type": "object", "properties": {}},
        },
    ),
    (
        "quant_trades",
        quant_trades,
        {
            "name": "quant_trades",
            "description": "Read recent closed trades (default scoped to live workspace) with net R-multiple, commission, swap, and exit_reason.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "minimum": 1, "maximum": 500},
                    "scope": {"type": "string", "enum": ["live", ""]},
                },
            },
        },
    ),
    (
        "quant_postmortems",
        quant_postmortems,
        {
            "name": "quant_postmortems",
            "description": "Read recent 6-class SIL trade postmortems (normal_variance, news_shock, liquidity_slippage, execution_error, regime_shift, logic_bug).",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200}
                },
            },
        },
    ),
    (
        "quant_macro_bias",
        quant_macro_bias,
        {
            "name": "quant_macro_bias",
            "description": "Read latest MacroBiasSnapshot for BTCUSD, USTEC, or XAUUSD (Polymarket FOMC odds, BTC derivatives crowding, VSI regime, confidence, stale flag).",
            "parameters": {
                "type": "object",
                "properties": {
                    "instrument": {"type": "string", "enum": USD_INSTRUMENTS}
                },
            },
        },
    ),
    (
        "quant_rag_search",
        quant_rag_search,
        {
            "name": "quant_rag_search",
            "description": "Search Hybrid RAG Knowledge Cards (Postgres + Qdrant) with fail-closed published_after freshness filtering. Use summary detail first.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "tickers": {"type": "array", "items": {"type": "string"}},
                    "card_types": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "enum": [
                                "macro_event",
                                "market_regime",
                                "trade_postmortem",
                                "strategy_hypothesis",
                                "falsification_lesson",
                            ],
                        },
                    },
                    "published_after": {
                        "type": "string",
                        "description": "ISO-8601 UTC cutoff",
                    },
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                    "detail": {"type": "string", "enum": ["summary", "full"]},
                },
                "required": ["query"],
            },
        },
    ),
    (
        "quant_rag_get",
        quant_rag_get,
        {
            "name": "quant_rag_get",
            "description": "Fetch full structured Knowledge Card details by card_id.",
            "parameters": {
                "type": "object",
                "properties": {"card_id": {"type": "string"}},
                "required": ["card_id"],
            },
        },
    ),
    (
        "quant_rag_ingest",
        quant_rag_ingest,
        {
            "name": "quant_rag_ingest",
            "description": "Ingest a fact-checked structured Knowledge Card. Enforces Evidence Contract (C/D/E sources cannot yield verdict=supported; macro_event requires published_at).",
            "parameters": {
                "type": "object",
                "properties": {
                    "card_id": {"type": "string"},
                    "card_type": {"type": "string"},
                    "title": {"type": "string"},
                    "summary": {"type": "string"},
                    "source_grade": {
                        "type": "string",
                        "enum": ["S", "A", "B", "C", "D", "E"],
                    },
                    "verdict": {
                        "type": "string",
                        "enum": ["supported", "contradicted", "mixed", "insufficient"],
                    },
                    "tickers": {"type": "array", "items": {"type": "string"}},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "source_url": {"type": "string"},
                    "core_claims": {"type": "array", "items": {"type": "string"}},
                    "fact_check": {"type": "object"},
                    "takeaways": {"type": "array", "items": {"type": "string"}},
                    "boundaries": {"type": "array", "items": {"type": "string"}},
                    "published_at": {"type": "string"},
                    "expires_at": {"type": "string"},
                },
                "required": [
                    "card_type",
                    "title",
                    "summary",
                    "source_grade",
                    "verdict",
                ],
            },
        },
    ),
    (
        "quant_rag_retract",
        quant_rag_retract,
        {
            "name": "quant_rag_retract",
            "description": "Retract a falsified Knowledge Card (strips dangling references) and optionally ingest a linked falsification_lesson meta-card.",
            "parameters": {
                "type": "object",
                "properties": {
                    "card_id": {"type": "string"},
                    "reason": {"type": "string"},
                    "lesson_card": {"type": "object"},
                },
                "required": ["card_id", "reason"],
            },
        },
    ),
    (
        "quant_backtest_wfo",
        quant_backtest_wfo,
        {
            "name": "quant_backtest_wfo",
            "description": "Run 5-fixture synthetic validation + rolling Walk-Forward (WFO) R-based backtest + multiple-testing hurdle on recorded bars. Read-only.",
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string"},
                    "timeframe": {"type": "string", "enum": ALL_TIMEFRAMES},
                    "family": {"type": "string", "enum": ALL_FAMILIES},
                    "params": {"type": "object"},
                    "workspace_id": {"type": "integer", "minimum": 1},
                    "instrument": {"type": "string", "enum": USD_INSTRUMENTS},
                    "session_start_utc": {"type": "string"},
                    "session_end_utc": {"type": "string"},
                    "folds": {"type": "integer", "minimum": 4, "maximum": 20},
                    "n_trials": {"type": "integer", "minimum": 1, "maximum": 100000},
                    "limit": {"type": "integer", "minimum": 160, "maximum": 60000},
                },
                "required": ["symbol", "family"],
            },
        },
    ),
    (
        "quant_rsi_pending",
        quant_rsi_pending,
        {
            "name": "quant_rsi_pending",
            "description": "Check deterministic R-based RSI trigger status and pull the Stage-2 diagnostic context packet when an improvement cycle is warranted.",
            "parameters": {
                "type": "object",
                "properties": {
                    "min_sample": {"type": "integer", "minimum": 15, "maximum": 500}
                },
            },
        },
    ),
    (
        "quant_propose_draft",
        quant_propose_draft,
        {
            "name": "quant_propose_draft",
            "description": "Submit a StrategySpec v2 candidate to brain's deterministic Stage-4 WFO & synthetic validator gate. Requires explicit risk_audit_verdict='PASS', falsifiable hypothesis, invalidation, and evidence_anchors. Creates a DRAFT workspace only (human activates).",
            "parameters": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "integer", "minimum": 1},
                    "name": {"type": "string"},
                    "instrument": {"type": "string", "enum": USD_INSTRUMENTS},
                    "symbol": {"type": "string"},
                    "timeframe": {"type": "string", "enum": ALL_TIMEFRAMES},
                    "family": {"type": "string", "enum": ALL_FAMILIES},
                    "params": {"type": "object"},
                    "hypothesis": {"type": "string"},
                    "invalidation": {"type": "string"},
                    "counter_scenario": {"type": "string"},
                    "evidence_anchors": {
                        "type": "array",
                        "items": {"type": "string", "minLength": 1},
                        "minItems": 1,
                    },
                    "risk_audit_verdict": {"type": "string", "enum": ["PASS", "FAIL"]},
                    "risk_audit_notes": {"type": "string"},
                    "target_wr": {"type": "number"},
                    "target_rr": {"type": "number"},
                },
                "required": [
                    "family",
                    "params",
                    "hypothesis",
                    "invalidation",
                    "evidence_anchors",
                    "risk_audit_verdict",
                ],
            },
        },
    ),
    (
        "mt5_positions",
        mt5_positions,
        {
            "name": "mt5_positions",
            "description": "Read-only list of open MT5 broker positions including ticket, symbol, volume, SL, TP, and profit.",
            "parameters": {"type": "object", "properties": {}},
        },
    ),
    (
        "mt5_halt",
        mt5_halt,
        {
            "name": "mt5_halt",
            "description": "Emergency account halt and flatten (source='hermes-agent'). There is no resume tool; only a human resumes from the dashboard.",
            "parameters": {
                "type": "object",
                "properties": {"reason": {"type": "string"}},
            },
        },
    ),
]


def register(ctx) -> None:
    for name, handler, schema in TOOL_SPECS:
        ctx.register_tool(name=name, toolset="trading", schema=schema, handler=handler)
