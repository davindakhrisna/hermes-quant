"""ForexFactory calendar adapter.

The weekly JSON feed is the same data the site publishes; it needs no key. Only
USD and multi-currency events can move the Nasdaq, so the other countries are
dropped before they become halt windows.
"""
from __future__ import annotations

from datetime import datetime, timezone

from news import Event

FEED_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
CURRENCIES = frozenset({"USD", "All"})
IMPACT_TIER = {"High": 1, "Medium": 2, "Low": 3}


def from_ff(rows: list[dict]) -> list[Event]:
    events: list[Event] = []
    for row in rows:
        country = str(row.get("country", "")).strip()
        if country not in CURRENCIES:
            continue
        tier = IMPACT_TIER.get(str(row.get("impact", "")).strip())
        if tier is None:
            continue
        raw = str(row.get("date", "")).strip()
        if not raw:
            continue
        try:
            at = datetime.fromisoformat(raw)
        except ValueError:
            continue
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        events.append(Event(name=str(row.get("title", "event")), at=at.astimezone(timezone.utc), tier=tier))
    return events


def fetch(url: str = FEED_URL, timeout: float = 10.0) -> list[Event]:
    import json
    import urllib.request

    request = urllib.request.Request(url, headers={"User-Agent": "hermes-quant/0.1"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return from_ff(json.loads(response.read()))
