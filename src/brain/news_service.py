"""News service: applies calendar blackouts to the control plane."""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import core_client
from headlines import bias as headline_bias
from headlines import fetch as fetch_headlines
from indicators.common import atr_last
from indicators.dv_zscore import compute_dv_zscore
from knowledge import HybridKnowledgeStore, KnowledgeCard, make_card_id
from macro import (
    SUPPORTED_INSTRUMENTS,
    build_macro_bias,
    fetch_btc_derivatives,
    fetch_fomc_odds,
)
from news import COOLDOWN, Event, halt_state
from news_feed import fetch as fetch_feed

CALENDAR = os.environ.get("NEWS_CALENDAR", "/app/news/calendar.json")
CALENDAR_CACHE = os.environ.get(
    "NEWS_CALENDAR_CACHE", str(Path(CALENDAR).with_name("calendar.live.json"))
)
INTERVAL = float(os.environ.get("NEWS_INTERVAL", "60"))
ATR_CACHE_SECONDS = float(os.environ.get("NEWS_ATR_CACHE_SECONDS", "60"))
SOURCE = os.environ.get("NEWS_SOURCE", "forexfactory")
CACHE_SECONDS = float(os.environ.get("NEWS_REFRESH_SECONDS", "1800"))
RETRY_SECONDS = float(os.environ.get("NEWS_RETRY_SECONDS", "600"))


def load(path: str = CALENDAR) -> list[Event]:
    with open(path, encoding="utf-8") as handle:
        rows = json.load(handle)
    return [
        Event(
            name=str(row["name"]),
            at=datetime.fromisoformat(str(row["at"])).astimezone(UTC),
            tier=int(row["tier"]),
        )
        for row in rows
    ]


def _write_calendar(events: list[Event]) -> None:
    path = Path(CALENDAR_CACHE)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "name": event.name,
            "at": event.at.astimezone(UTC).isoformat(),
            "tier": event.tier,
        }
        for event in sorted(events, key=lambda item: (item.at, item.name, item.tier))
    ]
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


_next_refresh_at: float = 0.0
_cache_loaded: bool = False
_cache_events: list[Event] = []


def events_now() -> list[Event]:
    global _cache_events, _cache_loaded, _next_refresh_at
    if SOURCE != "forexfactory":
        return load(CALENDAR)
    now = time.time()
    if _cache_loaded and now < _next_refresh_at:
        return _cache_events
    try:
        events = fetch_feed()
        if not events:
            raise ValueError("feed returned no USD high/medium events")
        _cache_events = events
        _cache_loaded = True
        _next_refresh_at = now + CACHE_SECONDS
        try:
            _write_calendar(events)
        except OSError as exc:
            print(f"news: calendar cache write failed ({exc})", flush=True)
        print(
            f"news: calendar refreshed ({len(events)} events, next in {int(CACHE_SECONDS)}s)",
            flush=True,
        )
        return events
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print(f"news: feed unavailable ({exc}), keeping the last calendar", flush=True)
        if not _cache_events:
            try:
                _cache_events = load(CALENDAR_CACHE)
            except (OSError, ValueError, KeyError, TypeError):
                _cache_events = []
        if not _cache_events:
            _cache_events = load(CALENDAR)
        _cache_loaded = True
        _next_refresh_at = now + RETRY_SECONDS
        return _cache_events


def needs_atr_ratio(now_utc: datetime, events: list[Event]) -> bool:
    """Return True only during the 1h post-cooldown window after a Tier-1 event."""
    for event in events:
        if (
            event.tier == 1
            and event.at + COOLDOWN
            < now_utc
            <= event.at + COOLDOWN + timedelta(hours=1)
        ):
            return True
    return False


class AtrRatioCache:
    """Caches ATR5/ATR20 across ticks so closed-bar ratios are not recomputed redundantly."""

    def __init__(self, ttl_seconds: float = ATR_CACHE_SECONDS) -> None:
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self._cached_at: float = 0.0
        self._cached_ratio: float = 1.0
        self._has_value: bool = False

    def get(self, client, now_mono: float | None = None) -> float:
        now = time.monotonic() if now_mono is None else now_mono
        if self._has_value and now - self._cached_at < self.ttl_seconds:
            return self._cached_ratio
        ratio = current_atr_ratio(client)
        self._cached_ratio = ratio
        self._cached_at = now
        self._has_value = True
        return ratio


def current_atr_ratio(client) -> float:
    """Compute live ATR5 / ATR20 ratio from the active workspace's recent closed bars."""
    import engine

    try:
        ws = client.workspace()
        rows = client.bars(ws["symbol"], ws["timeframe"], 40)
        if len(rows) < 22:
            return 1.0
        bars = [
            engine.Bar(
                ts=int(r["ts"]),
                open=float(r["open"]),
                high=float(r["high"]),
                low=float(r["low"]),
                close=float(r["close"]),
                volume=int(r.get("volume", 0)),
            )
            for r in rows
        ]
        fast = atr_last(bars, 5)
        slow = atr_last(bars, 20)
        return (fast / slow) if slow > 0 else 1.0
    except (OSError, ValueError, KeyError, RuntimeError):
        return 1.0


def current_vsi_regime(client) -> tuple[str, str]:
    """Return (instrument, vsi_regime) for the live workspace when bars suffice."""
    import engine

    try:
        ws = client.workspace()
        inst = str(ws.get("instrument") or "").upper()
        rows = client.bars(ws["symbol"], ws["timeframe"], 160)
        if len(rows) < 70:
            return inst, "normal"
        bars = [
            engine.Bar(
                ts=int(r["ts"]),
                open=float(r["open"]),
                high=float(r["high"]),
                low=float(r["low"]),
                close=float(r["close"]),
                volume=int(r.get("volume", 0)),
            )
            for r in rows
        ]
        snap = compute_dv_zscore(bars)
        return inst, (snap.regime if snap is not None else "normal")
    except (OSError, ValueError, KeyError, RuntimeError):
        return "", "normal"


_INGESTED_FOMC_CARDS: set[str] = set()


def publish_macro_snapshots(
    client,
    prev_fomc: dict | None = None,
    now_utc: datetime | None = None,
) -> dict | None:
    """Ingest Polymarket FOMC + BTC derivatives + RSS and persist MacroBiasSnapshots."""
    now = (now_utc or datetime.now(UTC)).astimezone(UTC)
    fomc: dict | None = None
    derivatives: dict | None = None
    h_bias: float | None = None
    evidence_ids: list[str] = []

    try:
        fomc = fetch_fomc_odds(prev_snapshot=prev_fomc)
    except (OSError, ValueError, KeyError, RuntimeError, TypeError, zlib.error) as exc:
        print(f"news: polymarket unavailable ({exc})", flush=True)

    try:
        derivatives = fetch_btc_derivatives()
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print(f"news: btc derivatives unavailable ({exc})", flush=True)

    try:
        items = fetch_headlines()
        h_bias = headline_bias(items)
        print(f"news: headlines={len(items)} bias={h_bias}", flush=True)
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print(f"news: headlines unavailable ({exc})", flush=True)

    if fomc and fomc.get("available"):
        day_key = now.strftime("%Y-%m-%d")
        fomc_card_id = make_card_id("fomc", f"{fomc.get('event_title', '')}:{day_key}")
        if fomc_card_id in _INGESTED_FOMC_CARDS:
            evidence_ids.append(fomc_card_id)
        else:
            try:
                card = KnowledgeCard(
                    card_id=fomc_card_id,
                    card_type="macro_event",
                    title=f"Polymarket FOMC odds: {fomc.get('event_title', 'next meeting')}",
                    summary=(
                        f"Implied hold={fomc.get('hold_prob', 0):.2f}, "
                        f"dovish={fomc.get('dovish_prob', 0):.2f}, "
                        f"hawkish={fomc.get('hawkish_prob', 0):.2f}, "
                        f"rate_tilt={fomc.get('rate_tilt', 0):+.2f}"
                    ),
                    tickers=["BTCUSD", "USTEC", "XAUUSD", "USD"],
                    tags=["macro/fomc", "macro/liquidity"],
                    source_url="https://gamma-api.polymarket.com/events",
                    source_grade="A",
                    verdict="supported",
                    core_claims=[f"FOMC rate tilt {fomc.get('rate_tilt', 0):+.2f}"],
                    fact_check={
                        "verified": [
                            f"Polymarket Gamma observed {fomc.get('observed_at', '')}"
                        ],
                        "discrepancies": [],
                        "unverifiable": [],
                    },
                    takeaways=[
                        "Market-implied Fed rate path coordinate for USD risk assets."
                    ],
                    boundaries=[
                        "Prediction market odds reflect pricing, not Fed commitment."
                    ],
                    published_at=now.isoformat().replace("+00:00", "Z"),
                    expires_at=datetime.fromtimestamp(now.timestamp() + 86400, tz=UTC)
                    .isoformat()
                    .replace("+00:00", "Z"),
                )
                HybridKnowledgeStore(client).ingest(card)
                _INGESTED_FOMC_CARDS.add(fomc_card_id)
                evidence_ids.append(card.card_id)
            except urllib.error.HTTPError as exc:
                if exc.code == 409:
                    _INGESTED_FOMC_CARDS.add(fomc_card_id)
                    evidence_ids.append(fomc_card_id)
                else:
                    print(f"news: fomc card ingest skipped ({exc})", flush=True)
            except (OSError, ValueError, KeyError, RuntimeError) as exc:
                print(f"news: fomc card ingest skipped ({exc})", flush=True)

    live_inst, live_vsi = current_vsi_regime(client)
    for inst in SUPPORTED_INSTRUMENTS:
        vsi = live_vsi if inst == live_inst else "normal"
        snap = build_macro_bias(
            instrument=inst,
            fomc=fomc,
            derivatives=derivatives if inst == "BTCUSD" else None,
            vsi_regime=vsi,
            headline_bias=h_bias,
            evidence_card_ids=evidence_ids,
            now_utc=now,
        )
        try:
            client.record_macro_bias(snap)
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            print(f"news: record_macro_bias({inst}) failed ({exc})", flush=True)
    return fomc if (fomc and fomc.get("available")) else prev_fomc


def sync_news_halt(
    client,
    now: datetime,
    events: list[Event],
    halted_by_news: bool,
    atr_ratio: float = 1.0,
) -> bool:
    """Apply or release a news blackout, surviving container restarts safely.

    If the control plane reports halted=True while the blackout window is clear,
    attempting resume(source='news') is safe because core rejects resume with
    HTTP 409 if any other source (human, weekly, kill) owns the active halt.
    """
    halted, reason = halt_state(now, events, atr_ratio=atr_ratio)
    if halted and not halted_by_news:
        client.halt(reason)
        print(f"news: halt {reason}", flush=True)
        return True
    if not halted:
        if halted_by_news:
            try:
                client.resume()
                print("news: resume", flush=True)
            except urllib.error.HTTPError as exc:
                if exc.code != 409:
                    raise
                print("news: resume deferred (non-news halt active)", flush=True)
            return False
        # Recovery after container restart during an active blackout.
        try:
            current = client.state()
        except (OSError, ValueError, KeyError, RuntimeError):
            return False
        if current.get("halted"):
            try:
                client.resume()
                print("news: recovered stale news halt after restart", flush=True)
            except urllib.error.HTTPError as exc:
                if exc.code != 409:
                    raise
    return halted_by_news


def main(
    stop_event: threading.Event | None = None,
    on_heartbeat=None,
) -> int:
    halted_by_news = False
    last_macro = 0.0
    prev_fomc: dict | None = None
    atr_cache = AtrRatioCache()
    while not (stop_event and stop_event.is_set()):
        if on_heartbeat is not None:
            on_heartbeat()
        try:
            if time.time() - last_macro >= 900:
                last_macro = time.time()
                prev_fomc = publish_macro_snapshots(core_client, prev_fomc=prev_fomc)
            now_utc = datetime.now(UTC)
            events = events_now()
            ratio = (
                atr_cache.get(core_client) if needs_atr_ratio(now_utc, events) else 0.0
            )
            halted_by_news = sync_news_halt(
                core_client, now_utc, events, halted_by_news, atr_ratio=ratio
            )
        except (
            OSError,
            ValueError,
            KeyError,
            RuntimeError,
            TypeError,
            ArithmeticError,
            zlib.error,
        ) as exc:
            print(f"news: {exc}", flush=True)
        if stop_event is not None:
            if stop_event.wait(INTERVAL):
                break
        else:
            time.sleep(INTERVAL)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
