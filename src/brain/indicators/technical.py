"""Causal technical indicators: RSI, ADX, Bollinger Bands, and OBV.

Ported from the core indicator collection with the same causal window rules:
every function reads only the supplied history, with no future-bar access.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence


def rsi_series(
    closes: Sequence[float],
    period: int = 14,
    *,
    flat_value: float = 100.0,
) -> list[float]:
    if period < 1:
        raise ValueError("rsi: period must be a positive integer")
    values = [float(value) for value in closes]
    if any(not math.isfinite(value) for value in values):
        raise ValueError("rsi: closes must be finite")
    out = [math.nan] * len(values)
    if len(values) < period + 1:
        return out
    deltas = [current - previous for previous, current in itertools.pairwise(values)]
    gains = [max(delta, 0.0) for delta in deltas]
    losses = [max(-delta, 0.0) for delta in deltas]
    avg_gain = math.fsum(gains[:period]) / period
    avg_loss = math.fsum(losses[:period]) / period

    def _value(gain: float, loss: float) -> float:
        if loss == 0.0:
            return flat_value if gain == 0.0 else 100.0
        return 100.0 - 100.0 / (1.0 + gain / loss)

    out[period] = _value(avg_gain, avg_loss)
    for index in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[index]) / period
        avg_loss = (avg_loss * (period - 1) + losses[index]) / period
        out[index + 1] = _value(avg_gain, avg_loss)
    return out


def rsi_last(
    closes: Sequence[float], period: int = 14, *, flat_value: float = 100.0
) -> float:
    return rsi_series(closes, period, flat_value=flat_value)[-1]


def bollinger_last(
    closes: Sequence[float], window: int = 20, num_std: float = 2.0
) -> tuple[float, float, float] | None:
    if window < 1:
        raise ValueError("bollinger: window must be >= 1")
    if not math.isfinite(num_std) or num_std < 0:
        raise ValueError("bollinger: num_std must be finite and >= 0")
    values = [float(value) for value in closes]
    if any(not math.isfinite(value) for value in values):
        raise ValueError("bollinger: closes must be finite")
    if len(values) < window:
        return None
    recent = values[-window:]
    mid = math.fsum(recent) / window
    variance = math.fsum((value - mid) ** 2 for value in recent) / window
    deviation = math.sqrt(max(variance, 0.0))
    return mid, mid + num_std * deviation, mid - num_std * deviation


def adx_last(bars: Sequence, period: int = 14) -> float:
    if period < 1:
        raise ValueError("adx: period must be a positive integer")
    if len(bars) < 2 * period:
        return math.nan
    trs: list[float] = []
    plus_dms: list[float] = []
    minus_dms: list[float] = []
    for previous, current in itertools.pairwise(bars):
        high = float(current.high)
        low = float(current.low)
        prev_high = float(previous.high)
        prev_low = float(previous.low)
        prev_close = float(previous.close)
        trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
        up_move = high - prev_high
        down_move = prev_low - low
        plus_dms.append(up_move if up_move > down_move and up_move > 0.0 else 0.0)
        minus_dms.append(down_move if down_move > up_move and down_move > 0.0 else 0.0)
    if any(not math.isfinite(value) for value in (*trs, *plus_dms, *minus_dms)):
        raise ValueError("adx: OHLC values must be finite")

    smooth_tr = math.fsum(trs[:period])
    smooth_plus = math.fsum(plus_dms[:period])
    smooth_minus = math.fsum(minus_dms[:period])
    dxs: list[float] = []

    def _append_dx() -> None:
        if smooth_tr <= 0.0:
            dxs.append(0.0)
            return
        plus_di = 100.0 * smooth_plus / smooth_tr
        minus_di = 100.0 * smooth_minus / smooth_tr
        total = plus_di + minus_di
        dxs.append(0.0 if total <= 0.0 else 100.0 * abs(plus_di - minus_di) / total)

    _append_dx()
    for index in range(period, len(trs)):
        smooth_tr = smooth_tr - smooth_tr / period + trs[index]
        smooth_plus = smooth_plus - smooth_plus / period + plus_dms[index]
        smooth_minus = smooth_minus - smooth_minus / period + minus_dms[index]
        _append_dx()
    if len(dxs) < period:
        return math.nan
    adx = math.fsum(dxs[:period]) / period
    for value in dxs[period:]:
        adx = (adx * (period - 1) + value) / period
    return adx


def adx_series(bars: Sequence, period: int = 14) -> list[float]:
    if period < 1:
        raise ValueError("adx: period must be a positive integer")
    n = len(bars)
    out = [math.nan] * n
    if n < 2 * period:
        return out
    trs = [0.0] * n
    plus_dms = [0.0] * n
    minus_dms = [0.0] * n
    for i in range(1, n):
        high = float(bars[i].high)
        low = float(bars[i].low)
        prev_high = float(bars[i - 1].high)
        prev_low = float(bars[i - 1].low)
        prev_close = float(bars[i - 1].close)
        trs[i] = max(high - low, abs(high - prev_close), abs(low - prev_close))
        up_move = high - prev_high
        down_move = prev_low - low
        plus_dms[i] = up_move if up_move > down_move and up_move > 0.0 else 0.0
        minus_dms[i] = down_move if down_move > up_move and down_move > 0.0 else 0.0
    smooth_tr = math.fsum(trs[1 : period + 1])
    smooth_plus = math.fsum(plus_dms[1 : period + 1])
    smooth_minus = math.fsum(minus_dms[1 : period + 1])

    def _dx() -> float:
        if smooth_tr <= 0.0:
            return 0.0
        plus_di = 100.0 * smooth_plus / smooth_tr
        minus_di = 100.0 * smooth_minus / smooth_tr
        total = plus_di + minus_di
        return 0.0 if total <= 0.0 else 100.0 * abs(plus_di - minus_di) / total

    dxs = [_dx()]
    for bar_index in range(period + 1, n):
        smooth_tr = smooth_tr - smooth_tr / period + trs[bar_index]
        smooth_plus = smooth_plus - smooth_plus / period + plus_dms[bar_index]
        smooth_minus = smooth_minus - smooth_minus / period + minus_dms[bar_index]
        dxs.append(_dx())
    if len(dxs) < period:
        return out
    adx = math.fsum(dxs[:period]) / period
    out[period + period - 1] = adx
    for pos in range(period, len(dxs)):
        adx = (adx * (period - 1) + dxs[pos]) / period
        out[period + pos] = adx
    return out


def obv_series(closes: Sequence[float], volumes: Sequence[int | float]) -> list[float]:
    close_values = [float(value) for value in closes]
    volume_values = [float(value) for value in volumes]
    if len(close_values) != len(volume_values):
        raise ValueError("obv: closes and volumes must have equal length")
    if any(not math.isfinite(value) for value in (*close_values, *volume_values)):
        raise ValueError("obv: closes and volumes must be finite")
    if not close_values:
        return []
    out = [0.0]
    for index in range(1, len(close_values)):
        previous = close_values[index - 1]
        current = close_values[index]
        volume = volume_values[index]
        if current > previous:
            out.append(out[-1] + volume)
        elif current < previous:
            out.append(out[-1] - volume)
        else:
            out.append(out[-1])
    return out
