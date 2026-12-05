"""News service: applies calendar blackouts to the control plane."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone

import core_client
from headlines import bias as headline_bias
from headlines import fetch as fetch_headlines
from news import Event, halt_state
from news_feed import fetch as fetch_feed

CALENDAR = os.environ.get("NEWS_CALENDAR", "/app/news/calendar.json")
INTERVAL = float(os.environ.get("NEWS_INTERVAL", "30"))
SOURCE = os.environ.get("NEWS_SOURCE", "forexfactory")


def load() -> list[Event]:
    with open(CALENDAR) as handle:
        rows = json.load(handle)
    return [
        Event(name=row["name"], at=datetime.fromisoformat(row["at"]).astimezone(timezone.utc), tier=int(row["tier"]))
        for row in rows
    ]


CACHE_SECONDS = 900.0
_cache: dict[str, object] = {"at": 0.0, "events": []}


def events_now() -> list[Event]:
    if SOURCE != "forexfactory":
        return load()
    now = time.time()
    cached = _cache["events"]
    if cached and now - float(_cache["at"]) < CACHE_SECONDS:
        return cached  # type: ignore[return-value]
    try:
        events = fetch_feed()
        _cache["events"] = events
        _cache["at"] = now
        return events
    except Exception as exc:  # noqa: BLE001 - fall back to the last good snapshot
        print(f"news: feed unavailable ({exc}), keeping the last calendar", flush=True)
        _cache["at"] = now  # back off before retrying, the feed rate-limits
        if cached:
            return cached  # type: ignore[return-value]
    return load()


def main() -> int:
    halted_by_news = False
    last_headlines = 0.0
    while True:
        try:
            if time.time() - last_headlines >= 300:
                last_headlines = time.time()
                try:
                    items = fetch_headlines()
                    print(f"news: headlines={len(items)} bias={headline_bias(items)}", flush=True)
                except Exception as exc:  # noqa: BLE001 - advisory only
                    print(f"news: headlines unavailable ({exc})", flush=True)
            events = events_now()
            halted, reason = halt_state(datetime.now(timezone.utc), events)
            if halted and not halted_by_news:
                core_client.halt(reason)
                halted_by_news = True
                print(f"news: halt {reason}", flush=True)
            elif not halted and halted_by_news:
                core_client.resume()
                halted_by_news = False
                print("news: resume", flush=True)
        except Exception as exc:  # noqa: BLE001 - keep the service alive
            print(f"news: {exc}", flush=True)
        time.sleep(INTERVAL)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())