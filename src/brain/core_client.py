"""Minimal client for the control plane API (stdlib only)."""
from __future__ import annotations

import json
import os
import urllib.error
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


def bars(symbol: str, timeframe: str, limit: int = 300) -> list[dict]:
    return _request("GET", f"/api/bars?symbol={symbol}&timeframe={timeframe}&limit={limit}")["bars"]


def symbol(name: str) -> dict:
    return _request("GET", f"/api/symbol?name={name}")


def workspace() -> dict:
    return _request("GET", "/api/workspace")


def price(name: str) -> dict:
    return _request("GET", f"/api/price?name={name}")


def create_workspace(name: str, config: dict, created_by: str = "rsi-agent") -> dict:
    return _request("POST", "/api/workspaces", {
        "name": name, "created_by": created_by, "config": config,
    })


def delete_workspace(workspace_id: int) -> dict:
    return _request("DELETE", f"/api/workspaces/{workspace_id}")


def rsi_cycles() -> list[dict]:
    return _request("GET", "/api/rsi/cycles")["cycles"]


def record_rsi_cycle(row: dict) -> dict:
    return _request("POST", "/api/rsi/cycles", row)


def create_proposal(workspace_id: int, config: dict, metrics: dict) -> dict:
    return _request("POST", "/api/proposals", {
        "workspace_id": workspace_id, "config": config, "metrics": metrics,
    })


def trades(limit: int = 200) -> list[dict]:
    return _request("GET", f"/api/trades?limit={limit}")["trades"]


def postmortems(limit: int = 200) -> list[dict]:
    return _request("GET", f"/api/postmortems?limit={limit}")["postmortems"]


def record_postmortem(row: dict) -> dict:
    return _request("POST", "/api/postmortems", row)


def place(intent: dict) -> dict:
    return _request("POST", "/api/intents", intent)


def halt(reason: str, source: str = "news") -> dict:
    return _request("POST", "/api/halt", {"reason": reason, "source": source})


def resume(source: str = "news") -> dict:
    return _request("POST", "/api/resume", {"source": source})