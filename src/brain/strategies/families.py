"""Strategy family implementations supporting StrategySpec v2."""

from __future__ import annotations

from collections.abc import Sequence

from indicators.common import atr_last, ema_last
from indicators.dv_zscore import (
    VSI_REGIME_EXTREME_PANIC,
    VSI_REGIME_OVERHEATED,
    compute_dv_zscore,
)
from indicators.kdas import anchored_vwap, latest_swing_anchor_ts
from strategies.spec import ExitSpec, RegimeFilterSpec

ALL_FAMILIES = (
    "donchian-breakout",
    "mean-reversion",
    "scalp-momentum",
    "dv-zscore-regime",
    "htf-trend-pullback",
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
