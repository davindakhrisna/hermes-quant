"""Zero-key Polymarket FOMC rate-path implied probability client & parser."""

from __future__ import annotations

import gzip
import json
import re
import urllib.request
from datetime import UTC, datetime

GAMMA_EVENTS_URL = (
    "https://gamma-api.polymarket.com/events?series_id=35&closed=false&limit=20"
)
USER_AGENT = "hermes-quant/1.0"

_BUCKET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "dec_50plus",
        re.compile(
            r"((cut|decrease|lower).*(50|75|100)\+?\s*bps|(50|75|100)\+?\s*bps.*(cut|decrease|lower))",
            re.IGNORECASE,
        ),
    ),
    (
        "dec_25",
        re.compile(
            r"((cut|decrease|lower).*25\s*bps|25\s*bps.*(cut|decrease|lower))",
            re.IGNORECASE,
        ),
    ),
    (
        "inc_50plus",
        re.compile(
            r"((hike|increase|raise).*(50|75|100)\+?\s*bps|(50|75|100)\+?\s*bps.*(hike|increase|raise))",
            re.IGNORECASE,
        ),
    ),
    (
        "inc_25",
        re.compile(
            r"((hike|increase|raise).*25\s*bps|25\s*bps.*(hike|increase|raise))",
            re.IGNORECASE,
        ),
    ),
    ("no_change", re.compile(r"(no\s+change|unchanged|hold|steady)", re.IGNORECASE)),
]

_FOMC_TITLE_RE = re.compile(r"^fed\s+(decision|interest\s+rate)", re.IGNORECASE)


def classify_fomc_bucket(label: str) -> str:
    for bucket, pattern in _BUCKET_PATTERNS:
        if pattern.search(label or ""):
            return bucket
    return "other"


def _yes_probability(market: dict) -> float | None:
    raw_prices = market.get("outcomePrices")
    if isinstance(raw_prices, str):
        try:
            raw_prices = json.loads(raw_prices)
        except json.JSONDecodeError:
            raw_prices = None
    if isinstance(raw_prices, list) and raw_prices:
        try:
            prob = float(raw_prices[0])
            if 0.0 <= prob <= 1.0:
                return prob
        except (TypeError, ValueError):
            pass
    best_bid = market.get("bestBid")
    best_ask = market.get("bestAsk")
    if best_bid is not None and best_ask is not None:
        try:
            mid = (float(best_bid) + float(best_ask)) / 2.0
            if 0.0 <= mid <= 1.0:
                return mid
        except (TypeError, ValueError):
            pass
    return None


def parse_fomc_events(
    events: list[dict],
    prev_snapshot: dict | None = None,
    observed_at: datetime | None = None,
    stale: bool = False,
) -> dict:
    """Extract canonical FOMC rate-decision buckets from Polymarket Gamma events.

    Delta vs prior snapshot is only populated when a previous bucket reading
    exists (never silently faked as 0.0).
    """
    obs = (observed_at or datetime.now(UTC)).astimezone(UTC)
    fomc_events = [
        ev
        for ev in events
        if not ev.get("closed")
        and _FOMC_TITLE_RE.search(str(ev.get("title", "")).strip())
    ]
    fomc_events.sort(key=lambda ev: str(ev.get("endDate") or "9999"))
    if not fomc_events:
        return {
            "available": False,
            "observed_at": obs.isoformat(),
            "stale": stale,
            "buckets": {},
            "coverage_gaps": ["no active FOMC event found in top Polymarket page"],
        }

    next_event = fomc_events[0]
    buckets: dict[str, float] = {}
    for market in next_event.get("markets") or []:
        label = str(market.get("groupItemTitle") or market.get("question") or "")
        prob = _yes_probability(market)
        if prob is None:
            continue
        bucket = classify_fomc_bucket(label)
        buckets[bucket] = round(buckets.get(bucket, 0.0) + prob, 4)

    prev_buckets = (prev_snapshot or {}).get("buckets") or {}
    delta_vs_prev: dict[str, float] = {}
    for bucket, prob in buckets.items():
        if bucket in prev_buckets:
            delta_vs_prev[bucket] = round(prob - float(prev_buckets[bucket]), 4)

    dovish = round(buckets.get("dec_25", 0.0) + buckets.get("dec_50plus", 0.0), 4)
    hawkish = round(buckets.get("inc_25", 0.0) + buckets.get("inc_50plus", 0.0), 4)
    hold = round(buckets.get("no_change", 0.0), 4)

    out: dict = {
        "available": bool(buckets),
        "event_title": str(next_event.get("title") or ""),
        "end_date": str(next_event.get("endDate") or ""),
        "observed_at": obs.isoformat(),
        "stale": stale,
        "buckets": buckets,
        "dovish_prob": dovish,
        "hawkish_prob": hawkish,
        "hold_prob": hold,
        "rate_tilt": round(dovish - hawkish, 4),
    }
    if delta_vs_prev:
        out["delta_vs_prev"] = delta_vs_prev
    return out


def decode_gamma_body(raw: bytes, content_encoding: str = "") -> list[dict]:
    """Decode raw Gamma API bytes, handling mandatory gzip compression cleanly."""
    is_gzip = "gzip" in (content_encoding or "").lower() or raw[:2] == b"\x1f\x8b"
    payload = gzip.decompress(raw) if is_gzip else raw
    events = json.loads(payload)
    if not isinstance(events, list):
        raise TypeError("polymarket: unexpected response shape")
    return events


def fetch_fomc_odds(timeout: float = 8.0, prev_snapshot: dict | None = None) -> dict:
    """Fetch latest active FOMC rate-path odds from Polymarket Gamma API (zero-key).

    Polymarket requires Accept-Encoding: gzip for /events pages with limit > 50.
    """
    req = urllib.request.Request(
        GAMMA_EVENTS_URL,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        cache_header = str(resp.headers.get("cf-cache-status", "")).upper()
        encoding = str(resp.headers.get("Content-Encoding", ""))
        stale = cache_header == "STALE"
        events = decode_gamma_body(resp.read(), encoding)
    return parse_fomc_events(events, prev_snapshot=prev_snapshot, stale=stale)
