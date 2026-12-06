"""Zero-key public crypto derivatives positioning client (Binance Futures).

Provides Open Interest, Funding Rate, Global L/S ratio, Top-Trader Whale ratio,
and Taker Buy/Sell ratio for BTCUSD regime and crowding detection.
"""

from __future__ import annotations

import json
import urllib.request
from datetime import UTC, datetime

BINANCE_FAPI = "https://fapi.binance.com"
USER_AGENT = "hermes-quant/1.0"


def _get_json(path: str, timeout: float = 6.0):
    req = urllib.request.Request(
        BINANCE_FAPI + path,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def evaluate_positioning(
    funding_rate: float | None = None,
    open_interest: float | None = None,
    ls_ratio: float | None = None,
    whale_ls_ratio: float | None = None,
    taker_ratio: float | None = None,
    coverage_gaps: list[str] | None = None,
    observed_at: datetime | None = None,
) -> dict:
    """Compute crowding regime & positioning score in [-1, 1] from raw metrics.

    Positive crowding_score = long-crowded / bullish taker momentum;
    extreme crowding (>= 0.65 or <= -0.65) flags squeeze risk.
    """
    obs = (observed_at or datetime.now(UTC)).astimezone(UTC)
    gaps = list(coverage_gaps or [])
    components: list[float] = []

    if funding_rate is not None:
        # Typical 8h funding: +0.0001 normal, >= +0.0005 overheated long, <= -0.0003 crowded short
        components.append(max(-1.0, min(1.0, funding_rate / 0.0005)))
    if ls_ratio is not None and ls_ratio > 0:
        components.append(max(-1.0, min(1.0, (ls_ratio - 1.0) / 1.0)))
    if whale_ls_ratio is not None and whale_ls_ratio > 0:
        components.append(max(-1.0, min(1.0, (whale_ls_ratio - 1.0) / 1.0)))
    if taker_ratio is not None and taker_ratio > 0:
        components.append(max(-1.0, min(1.0, (taker_ratio - 1.0) / 0.35)))

    score = round(sum(components) / len(components), 4) if components else 0.0
    if not components:
        regime = "unknown"
    elif score >= 0.55 or (funding_rate is not None and funding_rate >= 0.0005):
        regime = "crowded_long"
    elif score <= -0.55 or (funding_rate is not None and funding_rate <= -0.0003):
        regime = "crowded_short"
    else:
        regime = "balanced"

    return {
        "available": bool(components),
        "observed_at": obs.isoformat(),
        "funding_rate": funding_rate,
        "open_interest": open_interest,
        "ls_ratio": ls_ratio,
        "whale_ls_ratio": whale_ls_ratio,
        "taker_ratio": taker_ratio,
        "crowding_score": score,
        "crowding_regime": regime,
        "coverage_gaps": gaps,
    }


def fetch_btc_derivatives(symbol: str = "BTCUSDT", timeout: float = 6.0) -> dict:
    """Fetch public BTC futures derivatives positioning, degrading loudly per field."""
    funding_rate: float | None = None
    open_interest: float | None = None
    ls_ratio: float | None = None
    whale_ls_ratio: float | None = None
    taker_ratio: float | None = None
    gaps: list[str] = []

    try:
        prem = _get_json(f"/fapi/v1/premiumIndex?symbol={symbol}", timeout)
        funding_rate = float(prem["lastFundingRate"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        gaps.append(f"funding_rate: {exc}")

    try:
        oi = _get_json(f"/fapi/v1/openInterest?symbol={symbol}", timeout)
        open_interest = float(oi["openInterest"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        gaps.append(f"open_interest: {exc}")

    try:
        rows = _get_json(
            f"/futures/data/globalLongShortAccountRatio?symbol={symbol}&period=1h&limit=1",
            timeout,
        )
        if rows:
            ls_ratio = float(rows[-1]["longShortRatio"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        gaps.append(f"ls_ratio: {exc}")

    try:
        rows = _get_json(
            f"/futures/data/topLongShortPositionRatio?symbol={symbol}&period=1h&limit=1",
            timeout,
        )
        if rows:
            whale_ls_ratio = float(rows[-1]["longShortRatio"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        gaps.append(f"whale_ls_ratio: {exc}")

    try:
        rows = _get_json(
            f"/futures/data/takerlongshortRatio?symbol={symbol}&period=1h&limit=1",
            timeout,
        )
        if rows:
            taker_ratio = float(rows[-1]["buySellRatio"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        gaps.append(f"taker_ratio: {exc}")

    return evaluate_positioning(
        funding_rate=funding_rate,
        open_interest=open_interest,
        ls_ratio=ls_ratio,
        whale_ls_ratio=whale_ls_ratio,
        taker_ratio=taker_ratio,
        coverage_gaps=gaps,
    )
