"""Strategy family implementations supporting StrategySpec v2."""

from __future__ import annotations

import math
from collections.abc import Sequence

from indicators.common import atr_last, atr_series, ema_last, ema_series
from indicators.dv_zscore import (
    VSI_REGIME_EXTREME_PANIC,
    VSI_REGIME_OVERHEATED,
    compute_dv_zscore,
    dvz_series,
)
from indicators.kdas import anchored_vwap, latest_swing_anchor_ts
from indicators.technical import (
    adx_last,
    adx_series,
    bollinger_last,
    obv_series,
    rsi_last,
    rsi_series,
)
from strategies.spec import ExitSpec, RegimeFilterSpec

ALL_FAMILIES = (
    "donchian-breakout",
    "mean-reversion",
    "scalp-momentum",
    "dv-zscore-regime",
    "htf-trend-pullback",
    "technical-basic",
    "weekly-sniper",
)


class DVZScoreRegime:
    """Bi-directional causal DV-ZScore reversion with VSI regime & hard safety filters."""

    def __init__(
        self,
        er_period: int = 20,
        min_window: int = 10,
        max_window: int = 60,
        z_base: float = 1.6,
        vsi_power: float = 0.8,
        ema_period: int = 0,
        regime_filter: RegimeFilterSpec | None = None,
        exit_spec: ExitSpec | None = None,
    ) -> None:
        if er_period < 5 or min_window < 5 or max_window < min_window:
            raise ValueError("strategy: invalid dv-zscore window bounds")
        if z_base <= 0:
            raise ValueError("strategy: z_base must be > 0")
        self.er_period = er_period
        self.min_window = min_window
        self.max_window = max_window
        self.z_base = z_base
        self.vsi_power = vsi_power
        self.ema_period = max(0, ema_period)
        self.regime_filter = regime_filter or RegimeFilterSpec(
            vsi_enabled=True, panic_decel_required=True
        )
        self.exit_spec = exit_spec or ExitSpec(stop_atr=1.5, reward_ratio=1.8)
        self.atr_period = self.exit_spec.atr_period
        self.stop_atr = self.exit_spec.stop_atr
        self.reward_ratio = self.exit_spec.reward_ratio
        self.be_trigger_r = self.exit_spec.be_trigger_r
        self.trail_atr = self.exit_spec.trail_atr
        self.exit_on_reverse = self.exit_spec.exit_on_reverse
        self.max_hold_bars = self.exit_spec.max_hold_bars
        self.rejections: dict[str, int] = {
            "warmup": 0,
            "blocked_regime": 0,
            "gap_breaker": 0,
            "panic_decel": 0,
            "trend_filter": 0,
        }

    def stop_distance(self, bars: Sequence) -> float:
        return atr_last(bars, self.atr_period) * self.stop_atr

    def signal(self, bars: Sequence) -> int:
        snap = compute_dv_zscore(
            bars,
            er_period=self.er_period,
            min_window=self.min_window,
            max_window=self.max_window,
            z_base=self.z_base,
            vsi_power=self.vsi_power,
            atr_period=self.atr_period,
            gap_breaker_atr=self.regime_filter.gap_breaker_atr,
            gap_freeze_bars=self.regime_filter.gap_freeze_bars,
        )
        if snap is None:
            self.rejections["warmup"] += 1
            return 0
        if (
            self.regime_filter.vsi_enabled
            and snap.regime in self.regime_filter.block_regimes
        ):
            self.rejections["blocked_regime"] += 1
            return 0
        if snap.gap_breaker_active:
            self.rejections["gap_breaker"] += 1
            return 0

        side = 0
        if snap.z_score <= -snap.threshold:
            side = 1
        elif snap.z_score >= snap.threshold:
            side = -1
        if side == 0:
            return 0

        if self.regime_filter.panic_decel_required and snap.regime in (
            VSI_REGIME_OVERHEATED,
            VSI_REGIME_EXTREME_PANIC,
        ):
            ok = snap.panic_decel_long_ok if side == 1 else snap.panic_decel_short_ok
            if not ok:
                self.rejections["panic_decel"] += 1
                return 0

        if self.ema_period > 0:
            closes = [float(b.close) for b in bars]
            trend = ema_last(closes, self.ema_period)
            if trend > 0 and (
                (side == 1 and closes[-1] < trend * 0.98)
                or (side == -1 and closes[-1] > trend * 1.02)
            ):
                self.rejections["trend_filter"] += 1
                return 0

        return side

    def signals(self, bars: Sequence) -> list[int]:
        n = len(bars)
        out = [0] * n
        state = dvz_series(
            bars,
            er_period=self.er_period,
            min_window=self.min_window,
            max_window=self.max_window,
            z_base=self.z_base,
            vsi_power=self.vsi_power,
            atr_period=self.atr_period,
            gap_breaker_atr=self.regime_filter.gap_breaker_atr,
            gap_freeze_bars=self.regime_filter.gap_freeze_bars,
        )
        closes = [float(b.close) for b in bars]
        trend = ema_series(closes, self.ema_period) if self.ema_period > 0 else []
        for i in range(n):
            if not state["valid"][i]:
                continue
            if (
                self.regime_filter.vsi_enabled
                and state["regime"][i] in self.regime_filter.block_regimes
            ):
                continue
            if state["gap_breaker"][i]:
                continue
            z = state["z_score"][i]
            threshold = state["threshold"][i]
            side = 0
            if z <= -threshold:
                side = 1
            elif z >= threshold:
                side = -1
            if side == 0:
                continue
            if self.regime_filter.panic_decel_required and state["regime"][i] in (
                VSI_REGIME_OVERHEATED,
                VSI_REGIME_EXTREME_PANIC,
            ):
                ok = state["decel_long"][i] if side == 1 else state["decel_short"][i]
                if not ok:
                    continue
            if (
                self.ema_period > 0
                and trend[i] > 0
                and (
                    (side == 1 and closes[i] < trend[i] * 0.98)
                    or (side == -1 and closes[i] > trend[i] * 1.02)
                )
            ):
                continue
            out[i] = side
        return out


class HTFTrendPullback:
    """Trend alignment via slow EMA + KDAS Anchored VWAP pullback-and-reclaim entry."""

    def __init__(
        self,
        trend_ema: int = 80,
        swing_lookback: int = 50,
        regime_filter: RegimeFilterSpec | None = None,
        exit_spec: ExitSpec | None = None,
    ) -> None:
        if trend_ema < 10 or swing_lookback < 10:
            raise ValueError(
                "strategy: htf-trend-pullback needs trend_ema>=10, swing_lookback>=10"
            )
        self.trend_ema = trend_ema
        self.swing_lookback = swing_lookback
        self.regime_filter = regime_filter or RegimeFilterSpec(vsi_enabled=True)
        self.exit_spec = exit_spec or ExitSpec(stop_atr=1.5, reward_ratio=2.0)
        self.atr_period = self.exit_spec.atr_period
        self.stop_atr = self.exit_spec.stop_atr
        self.reward_ratio = self.exit_spec.reward_ratio
        self.be_trigger_r = self.exit_spec.be_trigger_r
        self.trail_atr = self.exit_spec.trail_atr
        self.exit_on_reverse = self.exit_spec.exit_on_reverse
        self.max_hold_bars = self.exit_spec.max_hold_bars

    def stop_distance(self, bars: Sequence) -> float:
        return atr_last(bars, self.atr_period) * self.stop_atr

    def signal(self, bars: Sequence) -> int:
        if len(bars) < max(self.trend_ema, self.swing_lookback) + 3:
            return 0
        if self.regime_filter.vsi_enabled:
            snap = compute_dv_zscore(
                bars,
                atr_period=self.atr_period,
                gap_breaker_atr=self.regime_filter.gap_breaker_atr,
                gap_freeze_bars=self.regime_filter.gap_freeze_bars,
            )
            if snap is not None and (
                snap.gap_breaker_active
                or snap.regime in self.regime_filter.block_regimes
            ):
                return 0

        closes = [float(b.close) for b in bars]
        trend_now = ema_last(closes, self.trend_ema)
        trend_prev = ema_last(closes[:-1], self.trend_ema)
        if trend_now <= 0 or trend_prev <= 0:
            return 0

        curr_close = closes[-1]
        prev_close = closes[-2]

        # Uptrend: EMA rising and price above trend -> reclaim swing-low KDAS AVWAP
        if curr_close > trend_now > trend_prev:
            anchor_ts = latest_swing_anchor_ts(bars, self.swing_lookback, mode="low")
            if anchor_ts is None:
                return 0
            avwap = anchored_vwap(bars, anchor_ts)
            if avwap is not None and prev_close <= avwap < curr_close:
                return 1

        # Downtrend: EMA falling and price below trend -> reject from swing-high KDAS AVWAP
        if curr_close < trend_now < trend_prev:
            anchor_ts = latest_swing_anchor_ts(bars, self.swing_lookback, mode="high")
            if anchor_ts is None:
                return 0
            avwap = anchored_vwap(bars, anchor_ts)
            if avwap is not None and prev_close >= avwap > curr_close:
                return -1

        return 0

    def signals(self, bars: Sequence) -> list[int]:
        n = len(bars)
        out = [0] * n
        closes = [float(b.close) for b in bars]
        volumes = [int(getattr(b, "volume", 0) or 0) for b in bars]
        trend = ema_series(closes, self.trend_ema)
        state = (
            dvz_series(
                bars,
                atr_period=self.atr_period,
                gap_breaker_atr=self.regime_filter.gap_breaker_atr,
                gap_freeze_bars=self.regime_filter.gap_freeze_bars,
            )
            if self.regime_filter.vsi_enabled
            else None
        )
        typical = [(float(b.high) + float(b.low) + float(b.close)) / 3.0 for b in bars]
        pref_tpv = [0.0] * (n + 1)
        pref_vol = [0.0] * (n + 1)
        pref_typ = [0.0] * (n + 1)
        for k in range(n):
            pref_tpv[k + 1] = pref_tpv[k] + typical[k] * max(0, volumes[k])
            pref_vol[k + 1] = pref_vol[k] + max(0, volumes[k])
            pref_typ[k + 1] = pref_typ[k] + typical[k]
        for i in range(max(self.trend_ema, self.swing_lookback) + 2, n):
            if state is not None and (
                state["gap_breaker"][i]
                or state["regime"][i] in self.regime_filter.block_regimes
            ):
                continue
            trend_now = trend[i]
            trend_prev = trend[i - 1]
            if trend_now <= 0 or trend_prev <= 0:
                continue
            curr_close = closes[i]
            prev_close = closes[i - 1]
            side = 0
            if curr_close > trend_now > trend_prev:
                window_start = max(0, i - self.swing_lookback + 1)
                anchor_idx = min(
                    range(window_start, i), key=lambda k: float(bars[k].low)
                )
                vol_sum = pref_vol[i + 1] - pref_vol[anchor_idx]
                if vol_sum > 0:
                    avwap = (pref_tpv[i + 1] - pref_tpv[anchor_idx]) / vol_sum
                else:
                    avwap = (pref_typ[i + 1] - pref_typ[anchor_idx]) / max(
                        1, i + 1 - anchor_idx
                    )
                if prev_close <= avwap < curr_close:
                    side = 1
            elif curr_close < trend_now < trend_prev:
                window_start = max(0, i - self.swing_lookback + 1)
                anchor_idx = max(
                    range(window_start, i), key=lambda k: float(bars[k].high)
                )
                vol_sum = pref_vol[i + 1] - pref_vol[anchor_idx]
                if vol_sum > 0:
                    avwap = (pref_tpv[i + 1] - pref_tpv[anchor_idx]) / vol_sum
                else:
                    avwap = (pref_typ[i + 1] - pref_typ[anchor_idx]) / max(
                        1, i + 1 - anchor_idx
                    )
                if prev_close >= avwap > curr_close:
                    side = -1
            out[i] = side
        return out


class WeeklySniper:
    """Trend-aligned pullback reclaim designed for one high-conviction trade per day."""

    def __init__(
        self,
        trend_ema: int = 200,
        fast_ema: int = 20,
        rsi_period: int = 14,
        rsi_pullback_max: float = 45.0,
        atr_ratio_cap: float = 0.0,
        regime_filter: RegimeFilterSpec | None = None,
        exit_spec: ExitSpec | None = None,
    ) -> None:
        if trend_ema < 20 or fast_ema < 2 or fast_ema >= trend_ema:
            raise ValueError("strategy: weekly-sniper needs fast_ema < trend_ema")
        if rsi_period < 2:
            raise ValueError("strategy: weekly-sniper rsi_period must be >= 2")
        if not (0.0 <= rsi_pullback_max <= 50.0):
            raise ValueError("strategy: weekly-sniper rsi_pullback_max must be 0..50")
        if atr_ratio_cap < 0:
            raise ValueError("strategy: weekly-sniper atr_ratio_cap must be >= 0")
        self.trend_ema = trend_ema
        self.fast_ema = fast_ema
        self.rsi_period = rsi_period
        self.rsi_pullback_max = rsi_pullback_max
        self.atr_ratio_cap = atr_ratio_cap
        self.regime_filter = regime_filter or RegimeFilterSpec(vsi_enabled=False)
        self.exit_spec = exit_spec or ExitSpec(stop_atr=1.5, reward_ratio=2.0)
        self.atr_period = self.exit_spec.atr_period
        self.stop_atr = self.exit_spec.stop_atr
        self.reward_ratio = self.exit_spec.reward_ratio
        self.be_trigger_r = self.exit_spec.be_trigger_r
        self.trail_atr = self.exit_spec.trail_atr
        self.exit_on_reverse = self.exit_spec.exit_on_reverse
        self.max_hold_bars = self.exit_spec.max_hold_bars

    def stop_distance(self, bars: Sequence) -> float:
        return atr_last(bars, self.atr_period) * self.stop_atr

    def signals(self, bars: Sequence) -> list[int]:
        n = len(bars)
        out = [0] * n
        warmup = max(self.trend_ema, self.fast_ema, self.rsi_period) + 2
        if n <= warmup:
            return out
        closes = [float(bar.close) for bar in bars]
        trend = ema_series(closes, self.trend_ema)
        fast = ema_series(closes, self.fast_ema)
        rsi = rsi_series(closes, self.rsi_period)
        fast_atr: list[float] = []
        slow_atr: list[float] = []
        if self.atr_ratio_cap > 0:
            fast_atr = atr_series(bars, 14)
            slow_atr = atr_series(bars, 96)
        for i in range(warmup, n):
            close = closes[i]
            prev = closes[i - 1]
            if trend[i] <= 0 or trend[i - 1] <= 0 or fast[i] <= 0 or fast[i - 1] <= 0:
                continue
            if not (math.isfinite(rsi[i]) and math.isfinite(rsi[i - 1])):
                continue
            if self.atr_ratio_cap > 0:
                f_atr = fast_atr[i]
                s_atr = slow_atr[i]
                if not (f_atr > 0 and s_atr > 0):
                    continue
                if not (math.isfinite(f_atr) and math.isfinite(s_atr)):
                    continue
                if f_atr / s_atr >= self.atr_ratio_cap:
                    continue
            if (
                trend[i] > trend[i - 1]
                and close > trend[i]
                and prev <= fast[i - 1]
                and close > fast[i]
                and rsi[i - 1] <= self.rsi_pullback_max
                and rsi[i] < 70.0
                and close > prev
            ):
                out[i] = 1
            elif (
                trend[i] < trend[i - 1]
                and close < trend[i]
                and prev >= fast[i - 1]
                and close < fast[i]
                and rsi[i - 1] >= 100.0 - self.rsi_pullback_max
                and rsi[i] > 30.0
                and close < prev
            ):
                out[i] = -1
        return out

    def signal(self, bars: Sequence) -> int:
        if not bars:
            return 0
        return self.signals(bars)[-1]


class TechnicalBasic:
    """Three-dimension vote: EMA/ADX trend, Bollinger/RSI reversion, OBV volume."""

    def __init__(
        self,
        ema_fast: int = 12,
        ema_slow: int = 26,
        adx_period: int = 14,
        adx_threshold: float = 25.0,
        bb_window: int = 20,
        bb_std: float = 2.0,
        rsi_period: int = 14,
        rsi_oversold: float = 30.0,
        rsi_overbought: float = 70.0,
        obv_ma_period: int = 20,
        volume_filter: bool = True,
        regime_filter: RegimeFilterSpec | None = None,
        exit_spec: ExitSpec | None = None,
    ) -> None:
        if ema_fast < 2 or ema_slow <= ema_fast:
            raise ValueError("strategy: technical-basic needs 2 <= ema_fast < ema_slow")
        if adx_period < 2 or adx_threshold < 0:
            raise ValueError(
                "strategy: technical-basic needs adx_period>=2, adx_threshold>=0"
            )
        if bb_window < 2 or bb_std <= 0:
            raise ValueError("strategy: technical-basic needs bb_window>=2, bb_std>0")
        if rsi_period < 2 or not 0 < rsi_oversold < rsi_overbought < 100:
            raise ValueError("strategy: technical-basic needs valid RSI bounds")
        if obv_ma_period < 2:
            raise ValueError("strategy: technical-basic needs obv_ma_period>=2")
        self.ema_fast = ema_fast
        self.ema_slow = ema_slow
        self.adx_period = adx_period
        self.adx_threshold = adx_threshold
        self.bb_window = bb_window
        self.bb_std = bb_std
        self.rsi_period = rsi_period
        self.rsi_oversold = rsi_oversold
        self.rsi_overbought = rsi_overbought
        self.obv_ma_period = obv_ma_period
        self.volume_filter = volume_filter
        self.regime_filter = regime_filter or RegimeFilterSpec()
        self.exit_spec = exit_spec or ExitSpec(stop_atr=1.5, reward_ratio=2.0)
        self.atr_period = self.exit_spec.atr_period
        self.stop_atr = self.exit_spec.stop_atr
        self.reward_ratio = self.exit_spec.reward_ratio
        self.be_trigger_r = self.exit_spec.be_trigger_r
        self.trail_atr = self.exit_spec.trail_atr
        self.exit_on_reverse = self.exit_spec.exit_on_reverse
        self.max_hold_bars = self.exit_spec.max_hold_bars
        self._warmup = max(
            3 * ema_slow,
            2 * adx_period + 1,
            bb_window + 1,
            rsi_period + 2,
            obv_ma_period + 2,
        )

    def stop_distance(self, bars: Sequence) -> float:
        return atr_last(bars, self.atr_period) * self.stop_atr

    def signal(self, bars: Sequence) -> int:
        if len(bars) < self._warmup:
            return 0
        if self.regime_filter.vsi_enabled:
            snap = compute_dv_zscore(
                bars,
                atr_period=self.atr_period,
                gap_breaker_atr=self.regime_filter.gap_breaker_atr,
                gap_freeze_bars=self.regime_filter.gap_freeze_bars,
            )
            if snap is not None and (
                snap.gap_breaker_active
                or snap.regime in self.regime_filter.block_regimes
            ):
                return 0
        window = bars[-self._warmup :]
        closes = [float(bar.close) for bar in window]
        fast = ema_last(closes, self.ema_fast)
        slow = ema_last(closes, self.ema_slow)
        adx = adx_last(window, self.adx_period)
        if fast <= 0 or slow <= 0 or not math.isfinite(adx):
            return 0
        trend_bull = fast > slow and adx > self.adx_threshold
        trend_bear = fast < slow and adx > self.adx_threshold
        bands = bollinger_last(closes, self.bb_window, self.bb_std)
        rsi = rsi_last(closes, self.rsi_period)
        if bands is None or not math.isfinite(rsi):
            return 0
        _, upper, lower = bands
        close = closes[-1]
        oversold = close < lower and rsi < self.rsi_oversold
        overbought = close > upper and rsi > self.rsi_overbought
        if self.volume_filter:
            volumes = [int(getattr(bar, "volume", 0) or 0) for bar in window]
            obv = obv_series(closes, volumes)
            obv_now = obv[-1]
            obv_mean = math.fsum(obv[-self.obv_ma_period :]) / self.obv_ma_period
            vol_bull = obv_now > obv_mean
            vol_bear = obv_now < obv_mean
        else:
            vol_bull = True
            vol_bear = True
        buy = (trend_bull or oversold) and vol_bull and not overbought
        sell = (trend_bear or overbought) and vol_bear and not oversold
        if buy and not sell:
            return 1
        if sell and not buy:
            return -1
        return 0

    def signals(self, bars: Sequence) -> list[int]:
        n = len(bars)
        out = [0] * n
        if n < self._warmup:
            return out
        closes = [float(b.close) for b in bars]
        volumes = [int(getattr(b, "volume", 0) or 0) for b in bars]
        fast_series = ema_series(closes, self.ema_fast)
        slow_series = ema_series(closes, self.ema_slow)
        adx_s = adx_series(bars, self.adx_period)
        rsi_s = rsi_series(closes, self.rsi_period)
        obv_s = obv_series(closes, volumes) if self.volume_filter else None
        state = (
            dvz_series(
                bars,
                atr_period=self.atr_period,
                gap_breaker_atr=self.regime_filter.gap_breaker_atr,
                gap_freeze_bars=self.regime_filter.gap_freeze_bars,
            )
            if self.regime_filter.vsi_enabled
            else None
        )
        pref = [0.0] * (n + 1)
        pref_sq = [0.0] * (n + 1)
        for k in range(n):
            pref[k + 1] = pref[k] + closes[k]
            pref_sq[k + 1] = pref_sq[k] + closes[k] * closes[k]
        obv_sum = 0.0
        if obv_s is not None:
            obv_sum = sum(obv_s[: min(self.obv_ma_period, n)])
        for i in range(self._warmup - 1, n):
            if state is not None and (
                state["gap_breaker"][i]
                or state["regime"][i] in self.regime_filter.block_regimes
            ):
                continue
            fast = fast_series[i]
            slow = slow_series[i]
            adx = adx_s[i]
            if fast <= 0 or slow <= 0 or not math.isfinite(adx):
                continue
            trend_bull = fast > slow and adx > self.adx_threshold
            trend_bear = fast < slow and adx > self.adx_threshold
            if i + 1 >= self.bb_window:
                lo = i + 1 - self.bb_window
                mid = (pref[i + 1] - pref[lo]) / self.bb_window
                var = max(
                    0.0, (pref_sq[i + 1] - pref_sq[lo]) / self.bb_window - mid * mid
                )
                dev = math.sqrt(var)
                upper = mid + self.bb_std * dev
                lower = mid - self.bb_std * dev
            else:
                upper = lower = 0.0
            rsi = rsi_s[i]
            if not math.isfinite(rsi):
                continue
            close = closes[i]
            oversold = close < lower and rsi < self.rsi_oversold
            overbought = close > upper and rsi > self.rsi_overbought
            if obv_s is not None:
                if i >= self.obv_ma_period:
                    obv_sum += obv_s[i] - obv_s[i - self.obv_ma_period]
                obv_now = obv_s[i]
                obv_mean = obv_sum / self.obv_ma_period
                vol_bull = obv_now > obv_mean
                vol_bear = obv_now < obv_mean
            else:
                vol_bull = True
                vol_bear = True
            buy = (trend_bull or oversold) and vol_bull and not overbought
            sell = (trend_bear or overbought) and vol_bear and not oversold
            if buy and not sell:
                out[i] = 1
            elif sell and not buy:
                out[i] = -1
        return out
