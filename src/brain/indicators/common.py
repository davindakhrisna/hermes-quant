"""Core causal math helpers for OHLCV bar series.

Every function operates strictly on bars[0..i] with zero future leakage.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence


def true_range(prev_close: float, high: float, low: float) -> float:
    return max(high - low, abs(high - prev_close), abs(low - prev_close))


def atr_series(bars: Sequence, period: int = 14) -> list[float]:
    """Causal simple moving average ATR series aligned 1:1 with bars."""
    n = len(bars)
    if n == 0 or period < 1:
        return [0.0] * n
    trs = [bars[0].high - bars[0].low]
    for prev, curr in itertools.pairwise(bars):
        trs.append(true_range(prev.close, curr.high, curr.low))
    out: list[float] = [0.0] * n
    running = 0.0
    for i, tr in enumerate(trs):
        running += tr
        if i >= period:
            running -= trs[i - period]
            out[i] = running / period
        elif i >= 1:
            out[i] = running / (i + 1)
    return out


def atr_last(bars: Sequence, period: int = 14) -> float:
    if len(bars) < 2 or period < 1:
        return 0.0
    window = bars[-period - 1 :]
    ranges = [
        true_range(prev.close, curr.high, curr.low)
        for prev, curr in itertools.pairwise(window)
    ]
    return sum(ranges) / len(ranges) if ranges else 0.0


def sma_last(values: Sequence[float], period: int) -> float:
    if period < 1 or len(values) < period:
        return 0.0
    window = values[-period:]
    return sum(window) / period


def ema_series(closes: Sequence[float], period: int) -> list[float]:
    """Causal SMA-seeded EMA series aligned 1:1 with closes."""
    n = len(closes)
    if n == 0 or period < 1:
        return [0.0] * n
    out = [0.0] * n
    if n < period:
        return out
    weight = 2.0 / (period + 1)
    val = sum(closes[:period]) / period
    out[period - 1] = val
    for i in range(period, n):
        val = closes[i] * weight + val * (1.0 - weight)
        out[i] = val
    return out


def ema_last(closes: Sequence[float], period: int) -> float:
    if period < 1 or len(closes) < period:
        return 0.0
    window = closes[-(period * 3) :]
    weight = 2.0 / (period + 1)
    val = sum(window[:period]) / period
    for price in window[period:]:
        val = price * weight + val * (1.0 - weight)
    return val


def ema_last_at(bars: Sequence, index: int, period: int) -> float:
    if period < 1 or index + 1 < period + 1:
        return 0.0
    start = max(0, index + 1 - period * 3)
    weight = 2.0 / (period + 1)
    value = sum(float(bars[k].close) for k in range(start, start + period)) / period
    for k in range(start + period, index + 1):
        value = float(bars[k].close) * weight + value * (1.0 - weight)
    return value


def kaufman_er(closes: Sequence[float], period: int = 20) -> float:
    """Kaufman Efficiency Ratio in [0.0, 1.0]: 1 = pure trend, 0 = pure chop."""
    if period < 2 or len(closes) <= period:
        return 0.0
    window = closes[-period - 1 :]
    direction = abs(window[-1] - window[0])
    volatility = sum(abs(b - a) for a, b in itertools.pairwise(window))
    if volatility <= 0.0 or not math.isfinite(volatility):
        return 0.0
    return max(0.0, min(1.0, direction / volatility))
