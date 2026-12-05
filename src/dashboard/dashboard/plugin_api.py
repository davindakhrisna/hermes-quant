"""Backend routes for the PnL dashboard plugin.

Mounted by the Hermes dashboard at /api/plugins/pnl/. The browser never talks
to the control plane: this module proxies over the internal compose network so
there is one origin, one session and no CORS surface.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from fastapi import APIRouter, HTTPException

router = APIRouter()

CORE_URL = os.environ.get("CORE_URL", "http://core:8080")


def _get(path: str) -> dict:
    url = CORE_URL.rstrip("/") + path
    try:
        with urllib.request.urlopen(url, timeout=4) as response:
            return json.loads(response.read())
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=f"control plane unavailable: {exc}") from exc


@router.get("/state")
def state() -> dict:
    return _get("/api/state")


@router.get("/summary")
def summary() -> dict:
    return _get("/api/pnl")


@router.get("/trades")
def trades() -> dict:
    return _get("/api/trades?limit=10")


@router.get("/gate")
def gate() -> dict:
    return _get("/api/gate")


@router.get("/settings")
def settings() -> dict:
    return _get("/api/settings")


@router.post("/settings/live")
def set_live(payload: dict) -> dict:
    allow = bool(payload.get("allow"))
    url = CORE_URL.rstrip("/") + "/api/settings/live"
    request = urllib.request.Request(
        url, data=json.dumps({"allow": allow}).encode(), method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=4) as response:
            return json.loads(response.read())
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=f"control plane unavailable: {exc}") from exc