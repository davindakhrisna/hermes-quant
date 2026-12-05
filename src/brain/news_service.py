"""News service: applies calendar blackouts to the control plane."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone

import core_client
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


def events_now() -> list[Event]:
    if SOURCE == "forexfactory":
        try:
            return fetch_feed()
        except Exception as exc:  # noqa: BLE001 - fall back to the bundled calendar
            print(f"news: feed unavailable ({exc}), using calendar", flush=True)
    return load()


def main() -> int:
    halted_by_news = False
    while True:
        try:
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