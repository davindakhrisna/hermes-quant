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


def telegram_runtime() -> dict:
    return _request("GET", "/api/copilot/telegram/runtime")


def mark_telegram_verified(verified: bool) -> dict:
    return _request(
        "POST", "/api/copilot/telegram/verify", {"verified": bool(verified)}
    )


def send_telegram_message(bot_token: str, chat_id: str, text: str) -> tuple[bool, str]:
    """Send a Telegram Bot API message directly using the user's own bot token."""
    token = bot_token.strip()
    chat = chat_id.strip()
    if not token or not chat:
        return False, "telegram bot_token and chat_id are required"
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = json.dumps(
        {
            "chat_id": chat,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
    ).encode()
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "hermes-quant/0.5"},
    )
    try:
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            parsed = json.loads(resp.read() or b"{}")
            if parsed.get("ok"):
                return True, ""
            return False, str(parsed.get("description") or "telegram returned ok=false")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        try:
            desc = json.loads(detail).get("description")
            if desc:
                return False, f"Telegram HTTP {exc.code}: {desc}"
        except ValueError:
            pass
        return False, f"Telegram HTTP {exc.code}: {detail or exc.reason}"
    except (OSError, ValueError, urllib.error.URLError) as exc:
        return False, str(exc)


def notify_telegram(text: str) -> tuple[bool, str]:
    """Deliver a notification via the verified Telegram bot stored in core."""
    try:
        cfg = telegram_runtime()
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        return False, str(exc)
    if not cfg.get("verified"):
        return False, "telegram bot is not verified"
    return send_telegram_message(
        str(cfg.get("bot_token") or ""),
        str(cfg.get("chat_id") or ""),
        text,
    )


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
