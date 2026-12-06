"""Backend routes for the Quant dashboard plugin.

Mounted by the Hermes dashboard at /api/plugins/quant/. The browser never talks
to the control plane: this module proxies over the internal compose network so
there is one origin, one session and no CORS surface.
"""

from __future__ import annotations

import http.client
import json
import os
import urllib.error
import urllib.request

from fastapi import APIRouter, HTTPException

router = APIRouter()

CORE_URL = os.environ.get("CORE_URL", "http://core:8080")
BRAIN_URL = os.environ.get("BRAIN_URL", "http://brain:8081")
CORE_ADMIN_TOKEN = os.environ.get("CORE_ADMIN_TOKEN", "")


def _headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = dict(extra or {})
    if CORE_ADMIN_TOKEN:
        headers["X-Admin-Token"] = CORE_ADMIN_TOKEN
    return headers


def _get(path: str, timeout: float = 6.0) -> dict:
    url = CORE_URL.rstrip("/") + path
    request = urllib.request.Request(url, headers=_headers())
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise HTTPException(status_code=exc.code, detail=detail or str(exc)) from exc
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        OSError,
        TimeoutError,
        ValueError,
    ) as exc:
        raise HTTPException(
            status_code=503, detail=f"control plane unavailable: {exc}"
        ) from exc


@router.get("/state")
def state() -> dict:
    return _get("/api/state")


@router.get("/workspace")
def workspace() -> dict:
    return _get("/api/workspace")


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


@router.get("/rsi-pending")
def rsi_pending(min_sample: int = 15) -> dict:
    url = BRAIN_URL.rstrip("/") + f"/rsi/pending?min_sample={int(min_sample)}"
    try:
        with urllib.request.urlopen(url, timeout=10.0) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise HTTPException(status_code=exc.code, detail=detail or str(exc)) from exc
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        OSError,
        TimeoutError,
        ValueError,
    ) as exc:
        raise HTTPException(
            status_code=503, detail=f"research plane unavailable: {exc}"
        ) from exc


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
    return _get("/api/trades?limit=15&scope=live")


@router.get("/positions")
def positions() -> dict:
    return _get("/api/positions")


@router.get("/postmortems")
def postmortems() -> dict:
    return _get("/api/postmortems?limit=15")


@router.get("/macro-bias")
def macro_bias(instrument: str = "BTCUSD") -> dict:
    inst = instrument.upper()
    if inst not in ("BTCUSD", "USTEC", "XAUUSD"):
        inst = "BTCUSD"
    return _get(f"/api/macro/bias?instrument={inst}")


@router.get("/gate")
def gate() -> dict:
    return _get("/api/gate")


@router.get("/metrics")
def metrics() -> dict:
    return _get("/api/metrics")


@router.get("/settings")
def settings() -> dict:
    return _get("/api/settings")


def _delete(path: str, timeout: float = 10.0) -> dict:
    url = CORE_URL.rstrip("/") + path
    request = urllib.request.Request(url, method="DELETE", headers=_headers())
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise HTTPException(status_code=exc.code, detail=detail or str(exc)) from exc
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        OSError,
        TimeoutError,
        ValueError,
    ) as exc:
        raise HTTPException(
            status_code=503, detail=f"control plane unavailable: {exc}"
        ) from exc


def _post(path: str, payload: dict, timeout: float = 25.0) -> dict:
    url = CORE_URL.rstrip("/") + path
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        method="POST",
        headers=_headers({"Content-Type": "application/json"}),
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise HTTPException(status_code=exc.code, detail=detail or str(exc)) from exc
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        OSError,
        TimeoutError,
        ValueError,
    ) as exc:
        raise HTTPException(
            status_code=503, detail=f"control plane unavailable: {exc}"
        ) from exc


@router.post("/settings/live")
def set_live(payload: dict) -> dict:
    return _post("/api/settings/live", {"allow": bool(payload.get("allow"))})


@router.post("/settings/guardrails")
def update_guardrails(payload: dict) -> dict:
    return _post("/api/settings/guardrails", dict(payload or {}))


@router.get("/viability")
def viability(symbol: str = "") -> dict:
    suffix = f"?symbol={symbol}" if symbol else ""
    return _get("/api/account/viability" + suffix, timeout=8.0)


@router.get("/copilot-signals")
def copilot_signals(limit: int = 30) -> dict:
    return _get(f"/api/copilot/signals?limit={int(limit)}")


@router.post("/copilot-signals/{signal_id}/ack")
def ack_copilot_signal(signal_id: int) -> dict:
    return _post(f"/api/copilot/signals/{signal_id}/ack", {})


@router.post("/copilot-signals/{signal_id}/dismiss")
def dismiss_copilot_signal(signal_id: int) -> dict:
    return _post(f"/api/copilot/signals/{signal_id}/dismiss", {})


@router.get("/copilot/telegram")
def copilot_telegram_get() -> dict:
    return _get("/api/copilot/telegram")


@router.post("/copilot/telegram")
def copilot_telegram_save(payload: dict) -> dict:
    return _post("/api/copilot/telegram", dict(payload or {}))


@router.post("/copilot/telegram/test")
def copilot_telegram_test() -> dict:
    url = BRAIN_URL.rstrip("/") + "/copilot/telegram/test"
    request = urllib.request.Request(
        url,
        data=b"{}",
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15.0) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise HTTPException(status_code=exc.code, detail=detail or str(exc)) from exc
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        OSError,
        TimeoutError,
        ValueError,
    ) as exc:
        raise HTTPException(
            status_code=503, detail=f"brain service unavailable: {exc}"
        ) from exc


@router.post("/halt")
def halt(payload: dict) -> dict:
    reason = str(payload.get("reason") or "manual dashboard halt")
    return _post("/api/halt", {"reason": reason, "source": "human"})


@router.post("/resume")
def resume() -> dict:
    return _post("/api/resume", {"source": ""})
