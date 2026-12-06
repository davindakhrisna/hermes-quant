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
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise HTTPException(status_code=exc.code, detail=detail or str(exc)) from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=f"control plane unavailable: {exc}") from exc


@router.get("/state")
def state() -> dict:
    return _get("/api/state")


@router.get("/summary")
def summary() -> dict:
    return _get("/api/pnl")


@router.get("/workspace-list")
def workspace_list() -> dict:
    return _get("/api/workspaces")


@router.post("/workspaces/{workspace_id}/activate")
def activate_workspace(workspace_id: int) -> dict:
    return _post(f"/api/workspaces/{workspace_id}/activate", {})


@router.post("/workspaces")
def create_workspace(payload: dict) -> dict:
    return _post("/api/workspaces", payload)


@router.post("/positions/close-all")
def close_all_positions() -> dict:
    return _post("/api/positions/close-all", {})


@router.get("/cycles")
def cycles() -> dict:
    return _get("/api/rsi/cycles")


@router.delete("/workspaces/{workspace_id}")
def delete_workspace(workspace_id: int) -> dict:
    return _delete(f"/api/workspaces/{workspace_id}")


@router.get("/proposals")
def proposals() -> dict:
    return _get("/api/proposals?status=quarantined")


@router.post("/proposals/{proposal_id}/promote")
def promote_proposal(proposal_id: int) -> dict:
    return _post(f"/api/proposals/{proposal_id}/promote", {})


@router.post("/proposals/{proposal_id}/reject")
def reject_proposal(proposal_id: int) -> dict:
    return _post(f"/api/proposals/{proposal_id}/reject", {})


@router.get("/trades")
def trades() -> dict:
    return _get("/api/trades?limit=10")


@router.get("/gate")
def gate() -> dict:
    return _get("/api/gate")


@router.get("/metrics")
def metrics() -> dict:
    return _get("/api/metrics")


@router.get("/settings")
def settings() -> dict:
    return _get("/api/settings")


def _delete(path: str) -> dict:
    url = CORE_URL.rstrip("/") + path
    request = urllib.request.Request(url, method="DELETE")
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise HTTPException(status_code=exc.code, detail=detail or str(exc)) from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=f"control plane unavailable: {exc}") from exc


def _post(path: str, payload: dict) -> dict:
    url = CORE_URL.rstrip("/") + path
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise HTTPException(status_code=exc.code, detail=detail or str(exc)) from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=f"control plane unavailable: {exc}") from exc


@router.post("/settings/live")
def set_live(payload: dict) -> dict:
    return _post("/api/settings/live", {"allow": bool(payload.get("allow"))})