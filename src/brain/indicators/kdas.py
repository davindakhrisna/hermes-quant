"""Causal Key-Day Anchored VWAP (KDAS) with fail-closed anchor boundary checks."""

from __future__ import annotations

from collections.abc import Sequence


def anchored_vwap(bars: Sequence, anchor_ts: int) -> float | None:
    """Compute Anchored VWAP from anchor_ts through bars[-1].

    Fail-closed: returns None if anchor_ts lies before bars[0].ts (truncated
    window) or after bars[-1].ts (future anchor), preventing silent drift.
    """
    if not bars:
        return None
    first_ts = int(bars[0].ts)
    last_ts = int(bars[-1].ts)
    if anchor_ts < first_ts or anchor_ts > last_ts:
        return None

    segment = [b for b in bars if int(b.ts) >= anchor_ts]
    if not segment:
        return None

    typical = [(float(b.high) + float(b.low) + float(b.close)) / 3.0 for b in segment]
    vols = [max(0.0, float(getattr(b, "volume", 0) or 0)) for b in segment]
    vol_sum = sum(vols)
    if vol_sum > 0.0:
        return sum(tp * v for tp, v in zip(typical, vols, strict=True)) / vol_sum
    return sum(typical) / len(typical)


def latest_swing_anchor_ts(
    bars: Sequence, lookback: int = 60, mode: str = "low"
) -> int | None:
    """Find the timestamp of the causal swing low or swing high in bars[-lookback:-1]."""
    if len(bars) < 3 or lookback < 2:
        return None
    window = bars[-min(lookback, len(bars)) : -1]
    if not window:
        return None
    if mode == "high":
        best = max(window, key=lambda b: float(b.high))
        return int(best.ts)
    if mode == "low":
        best = min(window, key=lambda b: float(b.low))
        return int(best.ts)
    raise ValueError(f"kdas: invalid swing mode {mode!r}")
