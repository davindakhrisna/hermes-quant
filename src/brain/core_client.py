"""Minimal client for the control plane API (stdlib only)."""
from __future__ import annotations

import json
import urllib.error
import urllib.request

CORE_URL = "http://core:8080"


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


def place(intent: dict) -> dict:
    return _request("POST", "/api/intents", intent)


def halt(reason: str, source: str = "news") -> dict:
    return _request("POST", "/api/halt", {"reason": reason, "source": source})


def resume(source: str = "news") -> dict:
    return _request("POST", "/api/resume", {"source": source})