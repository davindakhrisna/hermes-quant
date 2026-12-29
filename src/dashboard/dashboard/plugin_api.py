"""Backend routes for the Quant dashboard plugin.

Mounted by the Hermes dashboard at /api/plugins/quant/. The browser never talks
to the control plane: this module proxies over the internal compose network so
there is one origin, one session and no CORS surface.
"""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException

router = APIRouter()

CORE_URL = os.environ.get("CORE_URL", "http://core:8080")
BRAIN_URL = os.environ.get("BRAIN_URL", "http://brain:8081")
CORE_ADMIN_TOKEN = os.environ.get("CORE_ADMIN_TOKEN", "")
HERMES_HOME = os.environ.get("HERMES_HOME", "/opt/data")
HERMES_BIN = os.environ.get("HERMES_SEND_BIN", "/opt/hermes/.venv/bin/hermes")
HERMES_SEND_TIMEOUT = float(os.environ.get("HERMES_SEND_TIMEOUT_SECONDS", "120"))


def _hermes_send_whatsapp(text: str, chat_id: str = "") -> tuple[bool, str]:
    if not os.path.exists(HERMES_BIN):
        return False, f"Hermes CLI not found at {HERMES_BIN}"
    target = f"whatsapp:{chat_id}" if chat_id else "whatsapp"
    env = os.environ.copy()
    env["HERMES_HOME"] = HERMES_HOME
    env["HOME"] = HERMES_HOME
    try:
        proc = subprocess.run(
            [HERMES_BIN, "send", "--to", target, "--json", text],
            capture_output=True,
            text=True,
            timeout=HERMES_SEND_TIMEOUT,
            env=env,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    payload: dict = {}
    if proc.stdout.strip():
        try:
            parsed = json.loads(proc.stdout)
            if isinstance(parsed, dict):
                payload = parsed
        except ValueError:
            payload = {}
    if proc.returncode == 0 and payload.get("success") and not payload.get("error"):
        return True, ""
    detail = (
        str(payload.get("error") or "")
        or proc.stderr.strip()
        or proc.stdout.strip()
        or f"hermes send exited {proc.returncode}"
    )
    return False, detail


_WORKER_STATE: dict[str, object] = {
    "running": False,
    "started_at": None,
    "last_poll_at": None,
    "last_sent_at": None,
    "last_error": "",
}


def _notify_worker_loop() -> None:
    _WORKER_STATE["running"] = True
    failures = 0
    backoff = 2.0
    last_log = ""
    try:
        while True:
            time.sleep(backoff)
            _WORKER_STATE["last_poll_at"] = datetime.now(UTC).isoformat()
            try:
                claimed = _post("/api/notifications/claim", {}, timeout=10.0)
                note = claimed.get("notification")
                if not note:
                    blocked = str(claimed.get("blocked") or "")
                    if blocked:
                        _WORKER_STATE["last_error"] = blocked
                    failures = 0
                    backoff = 2.0
                    continue
                chat_id = str(note.get("chat_id") or "")
                ok, err = _hermes_send_whatsapp(str(note.get("text") or ""), chat_id)
                _post(
                    f"/api/notifications/{int(note['id'])}/ack",
                    {
                        "ok": ok,
                        "error": "" if ok else err,
                        "claim_token": str(note.get("claim_token") or ""),
                    },
                    timeout=10.0,
                )
                if ok:
                    _WORKER_STATE["last_sent_at"] = datetime.now(UTC).isoformat()
                    _WORKER_STATE["last_error"] = ""
                    failures = 0
                    backoff = 2.0
                    last_log = ""
                else:
                    _WORKER_STATE["last_error"] = err
                    failures += 1
                    backoff = min(60.0, 2.0 * (2 ** min(failures - 1, 5)))
                    log_line = (
                        f"quant: whatsapp notification #{note['id']} failed: {err}"
                    )
                    if failures == 1 or log_line != last_log or failures % 10 == 0:
                        print(log_line, flush=True)
                        last_log = log_line
            except (
                HTTPException,
                OSError,
                ValueError,
                KeyError,
                RuntimeError,
                TypeError,
                AttributeError,
                urllib.error.URLError,
            ) as exc:
                _WORKER_STATE["last_error"] = str(exc)
                failures += 1
                backoff = min(60.0, 2.0 * (2 ** min(failures - 1, 5)))
                log_line = f"quant: whatsapp outbox poll skipped ({exc})"
                if failures == 1 or log_line != last_log or failures % 10 == 0:
                    print(log_line, flush=True)
                    last_log = log_line
    finally:
        _WORKER_STATE["running"] = False


def _start_notify_worker() -> bool:
    if os.environ.get("QUANT_NOTIFY_WORKER", "1") != "1":
        print(
            "quant: whatsapp outbox worker disabled by QUANT_NOTIFY_WORKER", flush=True
        )
        return False
    if not os.path.exists(HERMES_BIN):
        print(
            f"quant: ERROR whatsapp outbox worker not started: Hermes CLI missing at {HERMES_BIN}",
            flush=True,
        )
        _WORKER_STATE["last_error"] = f"Hermes CLI missing at {HERMES_BIN}"
        return False
    _WORKER_STATE["started_at"] = datetime.now(UTC).isoformat()
    worker = threading.Thread(
        target=_notify_worker_loop, name="quant-whatsapp-outbox", daemon=True
    )
    worker.start()
    print("quant: whatsapp outbox worker started", flush=True)
    return True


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
    return _post(f"/api/workspaces/{int(workspace_id)}/activate", {})


@router.post("/workspaces")
def create_workspace(payload: dict) -> dict:
    return _post("/api/workspaces", payload)


@router.post("/workspaces/{workspace_id}/clone")
def clone_workspace(workspace_id: int) -> dict:
    return _post(f"/api/workspaces/{workspace_id}/clone", {})


@router.post("/workspaces/{workspace_id}/trade-window")
def update_trade_window(workspace_id: int, payload: dict) -> dict:
    return _post(f"/api/workspaces/{workspace_id}/trade-window", dict(payload or {}))


@router.get("/forward-tests")
def forward_tests() -> dict:
    data = _get("/api/replay-tests?status=all")
    return {"forward_tests": data.get("replay_tests", [])}


@router.get("/replay-tests")
def replay_tests() -> dict:
    return _get("/api/replay-tests?status=all")


@router.get("/paper-tracks")
def paper_tracks() -> dict:
    return _get("/api/paper-tracks")


@router.get("/slots")
def slots() -> dict:
    return _get("/api/slots")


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
def trades(limit: int = 200) -> dict:
    capped = max(1, min(int(limit), 1000))
    return _get(f"/api/trades?limit={capped}&scope=live")


@router.get("/positions")
def positions() -> dict:
    return _get("/api/positions")


@router.get("/deals")
def deals(days: int = 7) -> dict:
    capped = max(1, min(int(days), 365))
    return _get(f"/api/deals?days={capped}")


@router.get("/reconciliation")
def reconciliation() -> dict:
    return _get("/api/reconciliation")


@router.get("/postmortems")
def postmortems(limit: int = 15) -> dict:
    capped = max(1, min(int(limit), 200))
    data = _get("/api/postmortems")
    items = data.get("postmortems", [])
    if not isinstance(items, list):
        items = []
    return {"postmortems": items[:capped]}


@router.get("/macro-bias")
def macro_bias(instrument: str = "BTCUSD") -> dict:
    inst = instrument.upper()
    if inst not in ("BTCUSD", "USTEC", "XAUUSD"):
        inst = "BTCUSD"
    return _get(f"/api/macro/bias?instrument={inst}")


@router.get("/gate")
def gate(workspace_id: int | None = None) -> dict:
    if workspace_id:
        return _get(f"/api/gate?workspace_id={int(workspace_id)}")
    return _get("/api/gate")


@router.get("/canonical-symbols")
def canonical_symbols() -> dict:
    return _get("/api/canonical-symbols")


@router.post("/canonical-symbols/refresh")
def refresh_canonical_symbols() -> dict:
    return _post("/api/canonical-symbols/refresh", {})


@router.post("/canonical-symbols/{canonical}")
def set_canonical_symbol(canonical: str, payload: dict) -> dict:
    return _post(f"/api/canonical-symbols/{canonical}", dict(payload or {}))


@router.get("/broker")
def broker_status() -> dict:
    return _get("/api/broker", timeout=35.0)


@router.post("/broker/settings")
def update_broker_settings(payload: dict) -> dict:
    return _post("/api/broker/settings", dict(payload or {}), timeout=35.0)


@router.get("/mt5/instances")
def list_mt5_instances() -> dict:
    return _get("/api/mt5/instances", timeout=15.0)


@router.post("/mt5/instances")
def create_mt5_instance(payload: dict) -> dict:
    return _post("/api/mt5/instances", dict(payload or {}), timeout=120.0)


@router.patch("/mt5/instances/{slug}")
def update_mt5_instance(slug: str, payload: dict) -> dict:
    return _patch(f"/api/mt5/instances/{slug}", dict(payload or {}), timeout=25.0)


@router.delete("/mt5/instances/{slug}")
def delete_mt5_instance(slug: str, force: bool = False) -> dict:
    suffix = "?force=true" if force else ""
    return _delete(f"/api/mt5/instances/{slug}{suffix}", timeout=60.0)


@router.post("/mt5/instances/{slug}/restart")
def restart_mt5_instance(slug: str) -> dict:
    return _post(f"/api/mt5/instances/{slug}/restart", {}, timeout=120.0)


@router.post("/mt5/instances/{slug}/health-check")
def health_check_mt5_instance(slug: str, payload: dict | None = None) -> dict:
    return _post(
        f"/api/mt5/instances/{slug}/health-check",
        dict(payload or {}),
        timeout=45.0,
    )


@router.get("/mt5/executions")
def list_mt5_executions(limit: int = 50) -> dict:
    capped = max(1, min(int(limit), 200))
    return _get(f"/api/mt5/executions?limit={capped}", timeout=10.0)


@router.get("/cursors")
def cursors() -> dict:
    return _get("/api/replay/cursors")


@router.get("/knowledge")
def knowledge() -> dict:
    return _get("/api/knowledge/cards?status=active&limit=50")


@router.get("/equity-curve")
def equity_curve() -> dict:
    return _get("/api/equity-curve")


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
    return _send_json("POST", path, payload, timeout=timeout)


def _patch(path: str, payload: dict, timeout: float = 25.0) -> dict:
    return _send_json("PATCH", path, payload, timeout=timeout)


def _send_json(method: str, path: str, payload: dict, timeout: float = 25.0) -> dict:
    url = CORE_URL.rstrip("/") + path
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        method=method,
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


@router.get("/copilot/whatsapp")
def copilot_whatsapp_get() -> dict:
    return _get("/api/copilot/whatsapp")


@router.post("/copilot/whatsapp")
def copilot_whatsapp_save(payload: dict) -> dict:
    return _post("/api/copilot/whatsapp", dict(payload or {}))


@router.post("/copilot/whatsapp/test")
def copilot_whatsapp_test() -> dict:
    cfg = _get("/api/copilot/whatsapp/runtime")
    text = (
        "Hermes Quant WhatsApp connection verified.\n"
        f"Time: {datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S UTC')}\n"
        "Assist and Full modes are now unlocked."
    )
    ok, err = _hermes_send_whatsapp(text, str(cfg.get("chat_id") or ""))
    _post("/api/copilot/whatsapp/verify", {"verified": bool(ok)})
    if not ok:
        raise HTTPException(
            status_code=502,
            detail=f"Hermes WhatsApp test failed: {err}",
        )
    return {
        "ok": True,
        "verified": True,
        "message": "Test message delivered through Hermes WhatsApp connection.",
    }


@router.get("/notifications")
def notifications(limit: int = 50) -> dict:
    return _get(f"/api/notifications?limit={int(limit)}")


@router.get("/notifications/worker")
def notifications_worker() -> dict:
    return {"hermes_bin": HERMES_BIN, "worker": dict(_WORKER_STATE)}


@router.post("/halt")
def halt(payload: dict) -> dict:
    reason = str(payload.get("reason") or "manual dashboard halt")
    return _post("/api/halt", {"reason": reason, "source": "human"})


@router.post("/resume")
def resume() -> dict:
    return _post("/api/resume", {"source": ""})


if os.path.exists(HERMES_BIN):
    _start_notify_worker()
