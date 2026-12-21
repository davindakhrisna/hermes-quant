"""Minimal client for the control plane API (stdlib only)."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

CORE_URL = os.environ.get("CORE_URL", "http://core:8080")


def _request(method: str, path: str, body: dict | None = None, timeout: float = 5.0):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(CORE_URL + path, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = response.read()
    return json.loads(payload) if payload else {}


def state() -> dict:
    return _request("GET", "/api/state")


def settings() -> dict:
    return _request("GET", "/api/settings")


def positions() -> list[dict]:
    return _request("GET", "/api/positions")["positions"]


def modify_position(
    ticket: str | int, sl: float | None = None, tp: float | None = None
) -> dict:
    body: dict[str, float] = {}
    if sl is not None:
        body["sl"] = sl
    if tp is not None:
        body["tp"] = tp
    return _request("POST", f"/api/positions/{ticket}/modify", body)


def bars(
    symbol: str,
    timeframe: str,
    limit: int = 300,
    include_forming: bool = False,
) -> list[dict]:
    suffix = "&include_forming=1" if include_forming else ""
    return _request(
        "GET",
        f"/api/bars?symbol={symbol}&timeframe={timeframe}&limit={limit}{suffix}",
        timeout=15.0,
    )["bars"]


def symbol(name: str) -> dict:
    return _request("GET", f"/api/symbol?name={name}")


def workspace() -> dict:
    return _request("GET", "/api/workspace")


def price(name: str) -> dict:
    return _request("GET", f"/api/price?name={name}")


def create_workspace(name: str, config: dict, created_by: str = "rsi-agent") -> dict:
    return _request(
        "POST",
        "/api/workspaces",
        {
            "name": name,
            "created_by": created_by,
            "config": config,
        },
    )


def delete_workspace(workspace_id: int) -> dict:
    return _request("DELETE", f"/api/workspaces/{workspace_id}")


def workspaces() -> list[dict]:
    return _request("GET", "/api/workspaces")["workspaces"]


def replay_cursors() -> list[dict]:
    return _request("GET", "/api/replay/cursors", timeout=10.0).get("cursors", [])

def canonical_symbols() -> list[dict]:
    return _request("GET", "/api/canonical-symbols", timeout=10.0)["symbols"]


def gate(workspace_id: int) -> dict:
    return _request("GET", f"/api/gate?workspace_id={int(workspace_id)}", timeout=15.0)


def replay_tests_all() -> list[dict]:
    return _request("GET", "/api/replay-tests?status=all", timeout=15.0)["replay_tests"]


def slots() -> list[dict]:
    return _request("GET", "/api/slots", timeout=15.0)["slots"]


def replay_tests() -> list[dict]:
    return _request("GET", "/api/replay-tests?status=running", timeout=15.0)[
        "replay_tests"
    ]


def record_replay_result(
    test_id: int,
    trades: list[dict],
    last_bar_ts: int,
    complete: bool,
    error: str = "",
) -> dict:
    return _request(
        "POST",
        f"/api/replay-tests/{test_id}/result",
        {
            "trades": trades,
            "last_bar_ts": last_bar_ts,
            "complete": complete,
            "error": error,
        },
        timeout=30.0,
    )


def paper_tracks() -> list[dict]:
    return _request("GET", "/api/paper-tracks", timeout=15.0)["paper_tracks"]


def record_paper_result(
    track_id: int,
    trades: list[dict],
    last_bar_ts: int,
    equity: float,
    open_position: dict | None = None,
) -> dict:
    return _request(
        "POST",
        f"/api/paper-tracks/{track_id}/result",
        {
            "trades": trades,
            "last_bar_ts": last_bar_ts,
            "equity": equity,
            "open_position": open_position or {},
        },
        timeout=30.0,
    )


def replay_bars(
    symbol: str,
    timeframe: str,
    from_ts: int,
    to_ts: int | None = None,
    warmup: int = 3000,
) -> list[dict]:
    qs = (
        f"symbol={urllib.parse.quote(symbol)}&timeframe={urllib.parse.quote(timeframe)}"
        f"&from={int(from_ts)}&warmup={int(warmup)}"
    )
    if to_ts is not None:
        qs += f"&to={int(to_ts)}"
    return _request("GET", f"/api/replay/bars?{qs}", timeout=90.0)["bars"]


def research_bars(symbol: str, timeframe: str, limit: int = 1500) -> list[dict]:
    qs = (
        f"symbol={urllib.parse.quote(symbol)}&timeframe={urllib.parse.quote(timeframe)}"
        f"&limit={int(limit)}"
    )
    return _request("GET", f"/api/research/bars?{qs}", timeout=30.0)["bars"]


def news_events(from_ts: int, to_ts: int) -> list[dict]:
    return _request(
        "GET", f"/api/news/events?from={int(from_ts)}&to={int(to_ts)}", timeout=20.0
    )["events"]


def news_coverage(from_ts: int, to_ts: int) -> bool:
    payload = _request(
        "GET", f"/api/news/coverage?from={int(from_ts)}&to={int(to_ts)}", timeout=10.0
    )
    return bool(payload.get("covered"))


def pause_live_workspace(workspace_id: int, reasons: list[str]) -> dict:
    return _request(
        "POST",
        "/api/rsi/pause",
        {"workspace_id": workspace_id, "reasons": reasons},
        timeout=20.0,
    )


def rsi_cycles() -> list[dict]:
    return _request("GET", "/api/rsi/cycles")["cycles"]


def record_rsi_cycle(row: dict) -> dict:
    return _request("POST", "/api/rsi/cycles", row)


def create_proposal(workspace_id: int, config: dict, metrics: dict) -> dict:
    return _request(
        "POST",
        "/api/proposals",
        {
            "workspace_id": workspace_id,
            "config": config,
            "metrics": metrics,
        },
    )


def trades(limit: int = 200, scope: str = "") -> list[dict]:
    suffix = f"&scope={scope}" if scope else ""
    return _request("GET", f"/api/trades?limit={limit}{suffix}")["trades"]


def postmortems(limit: int = 200) -> list[dict]:
    return _request("GET", f"/api/postmortems?limit={limit}")["postmortems"]


def record_postmortem(row: dict) -> dict:
    return _request("POST", "/api/postmortems", row)


def place(intent: dict) -> dict:
    return _request("POST", "/api/intents", intent)


def close_position(ticket: str) -> dict:
    return _request(
        "POST", f"/api/positions/{urllib.parse.quote(str(ticket), safe='')}/close", {}
    )


def halt(reason: str, source: str = "news") -> dict:
    return _request("POST", "/api/halt", {"reason": reason, "source": source})


def resume(source: str = "news") -> dict:
    return _request("POST", "/api/resume", {"source": source})


def macro_bias(instrument: str = "BTCUSD") -> dict:
    q = urllib.parse.quote(instrument.upper())
    return _request("GET", f"/api/macro/bias?instrument={q}")


def macro_history(instrument: str = "BTCUSD", limit: int = 500) -> list[dict]:
    q = urllib.parse.quote(instrument.upper())
    return _request("GET", f"/api/macro/history?instrument={q}&limit={int(limit)}").get(
        "snapshots", []
    )


def copilot_signals(limit: int = 30) -> list[dict]:
    return _request("GET", f"/api/copilot/signals?limit={int(limit)}").get(
        "signals", []
    )


def record_copilot_signal(signal: dict) -> dict:
    return _request("POST", "/api/copilot/signals", signal)


def whatsapp_runtime() -> dict:
    return _request("GET", "/api/copilot/whatsapp/runtime")


def enqueue_notification(
    kind: str,
    text: str,
    workspace_id: int | None = None,
    payload: dict | None = None,
) -> dict:
    body: dict = {"kind": kind, "text": text, "payload": payload or {}}
    if workspace_id:
        body["workspace_id"] = int(workspace_id)
    return _request("POST", "/api/notifications", body, timeout=10.0)


def record_macro_bias(snapshot: dict) -> dict:
    return _request("POST", "/api/macro/bias", snapshot)


def knowledge_cards(
    status: str = "active",
    card_type: str = "",
    ticker: str = "",
    published_after: str = "",
    limit: int = 100,
) -> list[dict]:
    params: dict[str, str | int] = {"status": status, "limit": limit}
    if card_type:
        params["card_type"] = card_type
    if ticker:
        params["ticker"] = ticker
    if published_after:
        params["published_after"] = published_after
    qs = urllib.parse.urlencode(params)
    return _request("GET", f"/api/knowledge/cards?{qs}")["cards"]


def knowledge_card(card_id: str) -> dict:
    q = urllib.parse.quote(card_id, safe="")
    return _request("GET", f"/api/knowledge/cards/{q}")


def upsert_knowledge_card(card: dict) -> dict:
    return _request("POST", "/api/knowledge/cards", card)


def retract_knowledge_card(card_id: str, reason: str) -> dict:
    q = urllib.parse.quote(card_id, safe="")
    return _request("POST", f"/api/knowledge/cards/{q}/retract", {"reason": reason})
