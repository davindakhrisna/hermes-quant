"""Causal Dynamic Volatility Z-Score (DV-ZScore) & Dual-Factor VSI Regime Engine.

Computes:
1. Kaufman Efficiency Ratio (ER_t) -> adaptive lookback window N_t in [min_window, max_window]
2. Volume-weighted typical-price anchor mu_t (falls back to SMA if volume absent)
3. Dynamic Z-Score Z_t = (close - mu_t) / max(sigma_t, 0.005 * mu_t)
4. Dual-factor Volatility Sentiment Index (VSI = 0.5 * rHv + 0.5 * rAtr)
   classifying market state into 4 regimes:
   - low_vol_freeze  (VSI < 0.8)
   - normal          (0.8 <= VSI <= 1.25)
   - overheated      (1.25 < VSI <= 2.0)
   - extreme_panic   (VSI > 2.0 or rAtr > 2.2)
5. Hard safety filters: 3-ATR gap breaker & panic deceleration check.

All baselines use strictly causal windows (never reading future bars).
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass

from indicators.common import atr_series, kaufman_er, true_range

VSI_REGIME_LOW_VOL = "low_vol_freeze"
VSI_REGIME_NORMAL = "normal"
VSI_REGIME_OVERHEATED = "overheated"
VSI_REGIME_EXTREME_PANIC = "extreme_panic"


@dataclass(frozen=True)
class DVZSnapshot:
    er: float
    window: int
    anchor: float
    sigma: float
    z_score: float
    r_hv: float
    r_atr: float
    vsi: float
    regime: str
    threshold: float
    gap_breaker_active: bool
    panic_decel_long_ok: bool
    panic_decel_short_ok: bool


def classify_vsi_regime(vsi: float, r_atr: float) -> str:
    if vsi > 2.0 or r_atr > 2.2:
        return VSI_REGIME_EXTREME_PANIC
    if vsi > 1.25:
        return VSI_REGIME_OVERHEATED
    if vsi < 0.8:
        return VSI_REGIME_LOW_VOL
    return VSI_REGIME_NORMAL


def _log_return_vol(closes: Sequence[float], period: int) -> float:
    if len(closes) <= period or period < 2:
        return 0.0
    window = closes[-period - 1 :]
    rets: list[float] = []
    for prev, curr in itertools.pairwise(window):
        if prev > 0 and curr > 0:
            rets.append(math.log(curr / prev))
    if len(rets) < 2:
        return 0.0
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(max(0.0, var))


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def dvz_series(
    bars: Sequence,
    er_period: int = 20,
    min_window: int = 10,
    max_window: int = 60,
    z_base: float = 1.6,
    vsi_power: float = 0.8,
    hv_short: int = 20,
    hv_long: int = 120,
    atr_period: int = 14,
    gap_breaker_atr: float = 3.0,
    gap_freeze_bars: int = 3,
) -> dict[str, list]:
    n = len(bars)
    z_scores = [0.0] * n
    thresholds = [2.25] * n
    regimes = [""] * n
    gaps = [False] * n
    decel_long = [False] * n
    decel_short = [False] * n
    valid = [False] * n
    if n == 0:
        return {
            "valid": valid,
            "z_score": z_scores,
            "threshold": thresholds,
            "regime": regimes,
            "gap_breaker": gaps,
            "decel_long": decel_long,
            "decel_short": decel_short,
        }
    closes = [float(b.close) for b in bars]
    opens = [float(b.open) for b in bars]
    highs = [float(b.high) for b in bars]
    lows = [float(b.low) for b in bars]
    vols = [max(0.0, float(getattr(b, "volume", 0) or 0)) for b in bars]
    typical = [(highs[k] + lows[k] + closes[k]) / 3.0 for k in range(n)]
    atrs = atr_series(bars, atr_period)
    natrs = [atrs[k] / closes[k] if closes[k] > 0 else 0.0 for k in range(n)]
    lrs = [0.0] * n
    for k in range(1, n):
        if closes[k - 1] > 0 and closes[k] > 0:
            lrs[k] = math.log(closes[k] / closes[k - 1])
    absdiff = [0.0] * n
    for k in range(1, n):
        absdiff[k] = abs(closes[k] - closes[k - 1])
    pref_abs = [0.0] * (n + 1)
    pref_lr = [0.0] * (n + 1)
    pref_lr2 = [0.0] * (n + 1)
    pref_natr = [0.0] * (n + 1)
    for k in range(n):
        pref_abs[k + 1] = pref_abs[k] + absdiff[k]
        pref_lr[k + 1] = pref_lr[k] + lrs[k]
        pref_lr2[k + 1] = pref_lr2[k] + lrs[k] * lrs[k]
        pref_natr[k + 1] = pref_natr[k] + natrs[k]

    def _hv(end_bar: int, period: int) -> float:
        if period < 2 or end_bar < period:
            return 0.0
        # rets for lrs[end_bar-period+1 .. end_bar]
        lo = end_bar - period + 1
        hi = end_bar
        total = pref_lr[hi + 1] - pref_lr[lo]
        total2 = pref_lr2[hi + 1] - pref_lr2[lo]
        mean = total / period
        var = (total2 - period * mean * mean) / max(1, period - 1)
        return math.sqrt(max(0.0, var))

    needed = max(er_period + 2, max_window + 1, atr_period + 2)
    span = max(0, max_window - min_window)
    for i in range(needed - 1, n):
        direction = abs(closes[i - 1] - closes[i - 1 - er_period])
        volatility = pref_abs[i] - pref_abs[i - er_period]
        if volatility <= 0.0 or not math.isfinite(volatility):
            er = 0.0
        else:
            er = max(0.0, min(1.0, direction / volatility))
        window = round(max_window - er * span)
        window = max(min_window, min(max_window, window))
        start = i - window + 1
        vol_sum = sum(vols[start : i + 1])
        if vol_sum > 0.0:
            mu = sum(typical[k] * vols[k] for k in range(start, i + 1)) / vol_sum
        else:
            mu = sum(typical[start : i + 1]) / window
        if mu <= 0.0 or not math.isfinite(mu):
            continue
        variance = sum((closes[k] - mu) ** 2 for k in range(start, i + 1)) / max(
            1, window - 1
        )
        sigma = max(math.sqrt(max(0.0, variance)), 0.005 * mu)
        z = (closes[i] - mu) / sigma
        hv_long_eff = min(hv_long, i - 1)
        hv_short_eff = min(hv_short, max(5, hv_long_eff // 2))
        hv_fast = _hv(i - 1, hv_short_eff)
        hv_slow = _hv(i - 1, hv_long_eff)
        r_hv = hv_fast / hv_slow if hv_slow > 1e-12 else 1.0
        base_len = min(hv_long, max(atr_period, i))
        if base_len > 0:
            baseline = (pref_natr[i] - pref_natr[i - base_len]) / base_len
        else:
            baseline = 0.0
        r_atr = natrs[i - 1] / baseline if baseline > 1e-12 else 1.0
        vsi = _clamp(0.5 * r_hv + 0.5 * r_atr, 0.2, 5.0)
        gap_active = False
        if gap_breaker_atr > 0 and gap_freeze_bars > 0:
            start_idx = max(1, i + 1 - gap_freeze_bars)
            for idx in range(start_idx, i + 1):
                prev_atr = atrs[idx - 1]
                if (
                    prev_atr > 0
                    and abs(opens[idx] - closes[idx - 1]) > gap_breaker_atr * prev_atr
                ):
                    gap_active = True
                    break
        curr_tr = true_range(closes[i - 1], highs[i], lows[i])
        prev_tr = (
            true_range(closes[i - 2], highs[i - 1], lows[i - 1]) if i >= 2 else curr_tr
        )
        bar_span = highs[i] - lows[i]
        close_pos_long = (closes[i] - lows[i]) / bar_span if bar_span > 0 else 0.5
        close_pos_short = (highs[i] - closes[i]) / bar_span if bar_span > 0 else 0.5
        tr_decel = curr_tr < prev_tr
        z_scores[i] = z
        thresholds[i] = _clamp(z_base * (vsi**vsi_power), 0.75, 2.25)
        regimes[i] = classify_vsi_regime(vsi, r_atr)
        gaps[i] = gap_active
        decel_long[i] = tr_decel or close_pos_long >= 0.30
        decel_short[i] = tr_decel or close_pos_short >= 0.30
        valid[i] = True
    return {
        "valid": valid,
        "z_score": z_scores,
        "threshold": thresholds,
        "regime": regimes,
        "gap_breaker": gaps,
        "decel_long": decel_long,
        "decel_short": decel_short,
    }


def compute_dv_zscore(
    bars: Sequence,
    er_period: int = 20,
    min_window: int = 10,
    max_window: int = 60,
    z_base: float = 1.6,
    vsi_power: float = 0.8,
    hv_short: int = 20,
    hv_long: int = 120,
    atr_period: int = 14,
    gap_breaker_atr: float = 3.0,
    gap_freeze_bars: int = 3,
) -> DVZSnapshot | None:
    """Compute causal DV-ZScore & VSI regime snapshot at bars[-1].

    Returns None while warming up (insufficient history for the adaptive anchor).
    """
    needed = max(er_period + 2, max_window + 1, atr_period + 2)
    if len(bars) < needed:
        return None

    closes = [float(b.close) for b in bars]
    # Lock efficiency ratio on prior completed structure (v-1) when available
    er = kaufman_er(closes[:-1], er_period)
    span = max(0, max_window - min_window)
    # High ER (trending) -> shorter adaptive window; low ER (choppy) -> longer anchor
    window = round(max_window - er * span)
    window = max(min_window, min(max_window, window))

    anchor_bars = bars[-window:]
    typical = [
        (float(b.high) + float(b.low) + float(b.close)) / 3.0 for b in anchor_bars
    ]
    vols = [max(0.0, float(getattr(b, "volume", 0) or 0)) for b in anchor_bars]
    vol_sum = sum(vols)
    if vol_sum > 0.0:
        mu = sum(tp * v for tp, v in zip(typical, vols, strict=True)) / vol_sum
    else:
        mu = sum(typical) / len(typical)

    if mu <= 0.0 or not math.isfinite(mu):
        return None

    window_closes = [float(b.close) for b in anchor_bars]
    variance = sum((c - mu) ** 2 for c in window_closes) / max(
        1, len(window_closes) - 1
    )
    sigma = max(math.sqrt(max(0.0, variance)), 0.005 * mu)
    z_score = (closes[-1] - mu) / sigma

    # Dual-factor Volatility Sentiment Index (VSI)
    hv_long_eff = min(hv_long, len(closes) - 2)
    hv_short_eff = min(hv_short, max(5, hv_long_eff // 2))
    hv_fast = _log_return_vol(closes[:-1], hv_short_eff)
    hv_slow = _log_return_vol(closes[:-1], hv_long_eff)
    r_hv = (hv_fast / hv_slow) if hv_slow > 1e-12 else 1.0

    atrs = atr_series(bars, atr_period)
    natrs = [
        (a / float(b.close)) if float(b.close) > 0 else 0.0
        for a, b in zip(atrs, bars, strict=True)
    ]
    base_len = min(hv_long, max(atr_period, len(natrs) - 1))
    natr_baseline = sum(natrs[-base_len - 1 : -1]) / base_len if base_len > 0 else 0.0
    r_atr = (natrs[-2] / natr_baseline) if natr_baseline > 1e-12 else 1.0

    vsi = _clamp(0.5 * r_hv + 0.5 * r_atr, 0.2, 5.0)
    regime = classify_vsi_regime(vsi, r_atr)
    threshold = _clamp(z_base * (vsi**vsi_power), 0.75, 2.25)

    # 3-ATR Gap Breaker across recent gap_freeze_bars
    gap_active = False
    if gap_breaker_atr > 0 and gap_freeze_bars > 0:
        start_idx = max(1, len(bars) - gap_freeze_bars)
        for idx in range(start_idx, len(bars)):
            prev_atr = atrs[idx - 1]
            if prev_atr > 0:
                gap = abs(float(bars[idx].open) - float(bars[idx - 1].close))
                if gap > gap_breaker_atr * prev_atr:
                    gap_active = True
                    break

    # Panic Deceleration: TR_t < TR_{t-1} OR close recovers >= 30% from extreme
    curr_tr = true_range(
        float(bars[-2].close), float(bars[-1].high), float(bars[-1].low)
    )
    prev_tr = (
        true_range(float(bars[-3].close), float(bars[-2].high), float(bars[-2].low))
        if len(bars) >= 3
        else curr_tr
    )
    bar_span = float(bars[-1].high) - float(bars[-1].low)
    close_pos_long = (
        (float(bars[-1].close) - float(bars[-1].low)) / bar_span
        if bar_span > 0
        else 0.5
    )
    close_pos_short = (
        (float(bars[-1].high) - float(bars[-1].close)) / bar_span
        if bar_span > 0
        else 0.5
    )
    tr_decel = curr_tr < prev_tr
    panic_decel_long_ok = tr_decel or close_pos_long >= 0.30
    panic_decel_short_ok = tr_decel or close_pos_short >= 0.30

    return DVZSnapshot(
        er=er,
        window=window,
        anchor=mu,
        sigma=sigma,
        z_score=z_score,
        r_hv=r_hv,
        r_atr=r_atr,
        vsi=vsi,
        regime=regime,
        threshold=threshold,
        gap_breaker_active=gap_active,
        panic_decel_long_ok=panic_decel_long_ok,
        panic_decel_short_ok=panic_decel_short_ok,
    )
