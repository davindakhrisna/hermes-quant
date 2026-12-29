"""Compact multi-indicator market snapshot for Hermes (zero raw-bar context bloat)."""

from __future__ import annotations

import math
from dataclasses import asdict

from engine import Bar, normalize_timeframe
from indicators import (
    anchored_vwap,
    atr_last,
    compute_dv_zscore,
    ema_last,
    latest_swing_anchor_ts,
)


def build_market_snapshot(
    client,
    symbol: str,
    timeframe: str = "M15",
    limit: int = 200,
) -> dict:
    """Return live tick, symbol facts, recent 5 bars, EMAs, ATR, VSI/DV-ZScore, and KDAS."""
    symbol = str(symbol or "").strip()
    if not symbol:
        raise ValueError("symbol is required")
    timeframe = normalize_timeframe(timeframe, "M15")
    research_getter = getattr(client, "research_bars", None)
    bound_limit = min(max(int(limit), 50), 500)
    if callable(research_getter):
        rows = research_getter(symbol, timeframe, bound_limit)
    else:
        rows = client.bars(symbol, timeframe, bound_limit)
    bars = [
        Bar(
            ts=int(r["ts"]),
            open=float(r["open"]),
            high=float(r["high"]),
            low=float(r["low"]),
            close=float(r["close"]),
            volume=int(r.get("volume", 0)),
        )
        for r in rows
    ]
    tick: dict = {}
    tick_error = ""
    try:
        tick = client.price(symbol)
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        tick = {}
        tick_error = str(exc)
    sym_info: dict = {}
    symbol_error = ""
    try:
        sym_info = client.symbol(symbol)
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        sym_info = {}
        symbol_error = str(exc)

    if not bars:
        return {
            "symbol": symbol,
            "timeframe": timeframe,
            "bar_count": 0,
            "tick": tick,
            "symbol_info": sym_info,
            "error": "no bars recorded",
        }

    closes = [b.close for b in bars]
    last_close = closes[-1]
    atr14 = atr_last(bars, 14)
    atr5 = atr_last(bars, 5)
    atr20 = atr_last(bars, 20)
    ema20 = ema_last(closes, 20)
    ema50 = ema_last(closes, 50)
    ema200 = ema_last(closes, 200) if len(closes) >= 200 else 0.0

    dvz = compute_dv_zscore(bars)
    swing_low_ts = latest_swing_anchor_ts(bars, lookback=60, mode="low")
    swing_high_ts = latest_swing_anchor_ts(bars, lookback=60, mode="high")
    kdas_low = anchored_vwap(bars, swing_low_ts) if swing_low_ts is not None else None
    kdas_high = (
        anchored_vwap(bars, swing_high_ts) if swing_high_ts is not None else None
    )

    spread: float | None = None
    spread_to_atr: float | None = None
    if tick:
        try:
            bid = float(tick["bid"])
            ask = float(tick["ask"])
            if (
                not math.isfinite(bid)
                or not math.isfinite(ask)
                or bid <= 0
                or ask <= 0
                or ask < bid
            ):
                raise ValueError(f"invalid quote bid={bid} ask={ask}")
            spread = max(0.0, ask - bid)
            spread_to_atr = round(spread / atr14, 4) if atr14 > 0 else 0.0
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            tick_error = tick_error or str(exc)
            spread = None
            spread_to_atr = None

    bars_scope = "research" if callable(research_getter) else "live"
    payload = {
        "symbol": symbol,
        "timeframe": timeframe,
        "bars_scope": bars_scope,
        "bar_count": len(bars),
        "latest_bar_ts": bars[-1].ts,
        "last_close": round(last_close, 5),
        "tick": tick,
        "spread": round(spread, 6) if spread is not None else None,
        "spread_to_atr": spread_to_atr,
        "symbol_info": sym_info,
        "recent_bars": [
            {
                "ts": b.ts,
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
                "volume": b.volume,
            }
            for b in bars[-5:]
        ],
        "indicators": {
            "atr14": round(atr14, 5),
            "atr5_to_atr20": round(atr5 / atr20, 4) if atr20 > 0 else 1.0,
            "ema20": round(ema20, 5),
            "ema50": round(ema50, 5),
            "ema200": round(ema200, 5),
            "kdas_swing_low_avwap": round(kdas_low, 5)
            if kdas_low is not None
            else None,
            "kdas_swing_high_avwap": round(kdas_high, 5)
            if kdas_high is not None
            else None,
        },
        "dv_zscore": asdict(dvz) if dvz is not None else None,
    }
    if tick_error:
        payload["tick_error"] = tick_error
    if symbol_error:
        payload["symbol_error"] = symbol_error
    return payload
