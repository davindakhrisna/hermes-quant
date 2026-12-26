"""Core causal math helpers for OHLCV bar series.

Every function operates strictly on bars[0..i] with zero future leakage.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from functools import lru_cache


@lru_cache(maxsize=64)
def _ny_dst_bounds(year: int) -> tuple[datetime, datetime]:
    mar1 = datetime(year, 3, 1, tzinfo=UTC)
    mar_days = (6 - mar1.weekday()) % 7
    dst_start = datetime(year, 3, 1 + mar_days + 7, 7, tzinfo=UTC)
    nov1 = datetime(year, 11, 1, tzinfo=UTC)
    nov_days = (6 - nov1.weekday()) % 7
    dst_end = datetime(year, 11, 1 + nov_days, 6, tzinfo=UTC)
    return dst_start, dst_end


def et_datetime(ts: int) -> datetime:
    utc_dt = datetime.fromtimestamp(int(ts), tz=UTC)
    dst_start, dst_end = _ny_dst_bounds(utc_dt.year)
    offset_hours = 4 if dst_start <= utc_dt < dst_end else 5
    return utc_dt - timedelta(hours=offset_hours)


def true_range(prev_close: float, high: float, low: float) -> float:
    return max(high - low, abs(high - prev_close), abs(low - prev_close))


def atr_series(bars: Sequence, period: int = 14) -> list[float]:
    """Causal simple moving average ATR series aligned 1:1 with bars."""
    n = len(bars)
    if n == 0 or period < 1:
        return [0.0] * n
    trs = [0.0] * n
    for i in range(1, n):
        trs[i] = true_range(bars[i - 1].close, bars[i].high, bars[i].low)
    prefix = [0.0] * (n + 1)
    for i in range(n):
        prefix[i + 1] = prefix[i] + trs[i]
    out = [0.0] * n
    for i in range(1, n):
        if i <= period:
            out[i] = prefix[i + 1] / i
        else:
            out[i] = (prefix[i + 1] - prefix[i - period + 1]) / period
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
    return ema_series(closes, period)[-1]


def ema_last_at(bars: Sequence, index: int, period: int) -> float:
    if period < 1 or index < period - 1 or index >= len(bars):
        return 0.0
    return ema_last([float(bars[k].close) for k in range(index + 1)], period)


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
