"""Reference intraday strategy: Donchian breakout with an ATR stop."""

from __future__ import annotations

import itertools
from collections.abc import Sequence

from engine import Bar
from strategies.families import ALL_FAMILIES, DVZScoreRegime, HTFTrendPullback
from strategies.spec import ExitSpec, parse_strategy_spec


class DonchianBreakout:
    def __init__(
        self,
        lookback: int = 20,
        exit_lookback: int = 10,
        atr_period: int = 14,
        stop_atr: float = 1.5,
        reward_ratio: float = 2.0,
        ema_period: int = 0,
    ) -> None:
        if lookback < 2 or exit_lookback < 2:
            raise ValueError("strategy: lookbacks must be >= 2")
        if ema_period < 0:
            raise ValueError("strategy: ema_period must be >= 0")
        self.lookback = lookback
        self.exit_lookback = exit_lookback
        self.atr_period = atr_period
        self.stop_atr = stop_atr
        self.reward_ratio = reward_ratio
        self.ema_period = ema_period

    def _atr(self, bars: Sequence[Bar]) -> float:
        window = bars[-self.atr_period - 1 :]
        if len(window) < 2:
            return 0.0
        ranges = []
        for previous, current in itertools.pairwise(window):
            ranges.append(
                max(
                    current.high - current.low,
                    abs(current.high - previous.close),
                    abs(current.low - previous.close),
                )
            )
        return sum(ranges) / len(ranges) if ranges else 0.0

    def stop_distance(self, bars: Sequence[Bar]) -> float:
        return self._atr(bars) * self.stop_atr

    def _ema(self, bars: Sequence[Bar]) -> float:
        if self.ema_period <= 0 or len(bars) < self.ema_period + 1:
            return 0.0
        # Warm up across up to 3x ema_period bars (or all available) for accurate EMA.
        window = bars[-(self.ema_period * 3) :]
        weight = 2.0 / (self.ema_period + 1)
        seed = window[: self.ema_period]
        value = sum(b.close for b in seed) / len(seed)
        for bar in window[self.ema_period :]:
            value = bar.close * weight + value * (1.0 - weight)
        return value

    def signal(self, bars: Sequence[Bar]) -> int:
        if len(bars) < max(self.lookback, self.exit_lookback) + 1:
            return 0
        history = bars[-self.lookback - 1 : -1]
        prior_high = max(b.high for b in history)
        prior_low = min(b.low for b in history)
        close = bars[-1].close
        side = 0
        if close > prior_high:
            side = 1
        elif close < prior_low:
            side = -1
        if side and self.ema_period > 0:
            trend = self._ema(bars)
            if trend > 0 and (
                (side == 1 and close <= trend) or (side == -1 and close >= trend)
            ):
                side = 0
        return side


class MeanReversion:
    """Fade a close stretched z standard deviations away from its mean."""

    def __init__(
        self,
        period: int = 20,
        z_entry: float = 2.0,
        atr_period: int = 14,
        stop_atr: float = 1.5,
        reward_ratio: float = 1.0,
    ) -> None:
        if period < 5:
            raise ValueError("strategy: mean-reversion period must be >= 5")
        if z_entry <= 0:
            raise ValueError("strategy: z_entry must be > 0")
        self.period = period
        self.z_entry = z_entry
        self.atr_period = atr_period
        self.stop_atr = stop_atr
        self.reward_ratio = reward_ratio

    def _atr(self, bars: Sequence[Bar]) -> float:
        window = bars[-self.atr_period - 1 :]
        if len(window) < 2:
            return 0.0
        ranges = []
        for previous, current in itertools.pairwise(window):
            ranges.append(
                max(
                    current.high - current.low,
                    abs(current.high - previous.close),
                    abs(current.low - previous.close),
                )
            )
        return sum(ranges) / len(ranges) if ranges else 0.0

    def stop_distance(self, bars: Sequence[Bar]) -> float:
        return self._atr(bars) * self.stop_atr

    def signal(self, bars: Sequence[Bar]) -> int:
        if len(bars) < self.period + 1:
            return 0
        window = bars[-self.period :]
        closes = [bar.close for bar in window]
        mean = sum(closes) / len(closes)
        variance = sum((close - mean) ** 2 for close in closes) / len(closes)
        if variance <= 0:
            return 0
        z_score = (bars[-1].close - mean) / variance**0.5
        if z_score <= -self.z_entry:
            return 1
        if z_score >= self.z_entry:
            return -1
        return 0


class ScalpMomentum:
    """Fast/slow EMA crossover with an ATR stop, built for M1 and M5."""

    def __init__(
        self,
        fast: int = 5,
        slow: int = 15,
        atr_period: int = 14,
        stop_atr: float = 1.0,
        reward_ratio: float = 1.0,
        min_atr_ratio: float = 0.0,
    ) -> None:
        if fast < 2 or slow <= fast:
            raise ValueError("strategy: scalp needs 2 <= fast < slow")
        if min_atr_ratio < 0:
            raise ValueError("strategy: min_atr_ratio must be >= 0")
        self.fast = fast
        self.slow = slow
        self.atr_period = atr_period
        self.stop_atr = stop_atr
        self.reward_ratio = reward_ratio
        self.min_atr_ratio = min_atr_ratio

    def _atr(self, bars: Sequence[Bar]) -> float:
        window = bars[-self.atr_period - 1 :]
        if len(window) < 2:
            return 0.0
        ranges = []
        for previous, current in itertools.pairwise(window):
            ranges.append(
                max(
                    current.high - current.low,
                    abs(current.high - previous.close),
                    abs(current.low - previous.close),
                )
            )
        return sum(ranges) / len(ranges) if ranges else 0.0

    def stop_distance(self, bars: Sequence[Bar]) -> float:
        return self._atr(bars) * self.stop_atr

    def _ema(self, bars: Sequence[Bar], period: int) -> float:
        if len(bars) < period + 1:
            return 0.0
        window = bars[-(period * 3) :]
        weight = 2.0 / (period + 1)
        seed = window[:period]
        value = sum(b.close for b in seed) / len(seed)
        for bar in window[period:]:
            value = bar.close * weight + value * (1.0 - weight)
        return value

    def signal(self, bars: Sequence[Bar]) -> int:
        if len(bars) < self.slow + 2:
            return 0
        if (
            self.min_atr_ratio > 0
            and bars[-1].close > 0
            and self._atr(bars) / bars[-1].close < self.min_atr_ratio
        ):
            return 0
        fast_now = self._ema(bars, self.fast)
        slow_now = self._ema(bars, self.slow)
        fast_prev = self._ema(bars[:-1], self.fast)
        slow_prev = self._ema(bars[:-1], self.slow)
        if fast_prev <= slow_prev and fast_now > slow_now:
            return 1
        if fast_prev >= slow_prev and fast_now < slow_now:
            return -1
        return 0


def _attach_exit_spec(strategy, exit_spec: ExitSpec):
    strategy.exit_spec = exit_spec
    strategy.be_trigger_r = exit_spec.be_trigger_r
    strategy.trail_atr = exit_spec.trail_atr
    strategy.exit_on_reverse = exit_spec.exit_on_reverse
    strategy.max_hold_bars = exit_spec.max_hold_bars
    return strategy


def make_strategy(params: dict | None, family: str = "donchian-breakout"):
    """Build any StrategySpec v1/v2 strategy family from workspace parameters."""
    if family not in ALL_FAMILIES:
        raise ValueError(f"strategy: unknown family {family!r}")
    spec = parse_strategy_spec(params, family)
    entry = spec.entry
    ex = spec.exit

    if family == "dv-zscore-regime":
        return DVZScoreRegime(
            er_period=int(entry.get("er_period", 20)),
            min_window=int(entry.get("min_window", 10)),
            max_window=int(entry.get("max_window", 60)),
            z_base=float(entry.get("z_base", 1.6)),
            vsi_power=float(entry.get("vsi_power", 0.8)),
            ema_period=int(entry.get("ema_period", 0)),
            regime_filter=spec.regime_filter,
            exit_spec=ex,
        )
    if family == "htf-trend-pullback":
        return HTFTrendPullback(
            trend_ema=int(entry.get("trend_ema", 80)),
            swing_lookback=int(entry.get("swing_lookback", 50)),
            regime_filter=spec.regime_filter,
            exit_spec=ex,
        )
    if family == "mean-reversion":
        return _attach_exit_spec(
            MeanReversion(
                period=int(entry.get("period", 20)),
                z_entry=float(entry.get("z_entry", 2.0)),
                atr_period=ex.atr_period,
                stop_atr=ex.stop_atr,
                reward_ratio=ex.reward_ratio,
            ),
            ex,
        )
    if family == "scalp-momentum":
        return _attach_exit_spec(
            ScalpMomentum(
                fast=int(entry.get("fast", 5)),
                slow=int(entry.get("slow", 15)),
                atr_period=ex.atr_period,
                stop_atr=ex.stop_atr,
                reward_ratio=ex.reward_ratio,
                min_atr_ratio=float(entry.get("min_atr_ratio", 0.0)),
            ),
            ex,
        )
    return _attach_exit_spec(
        DonchianBreakout(
            lookback=int(entry.get("lookback", 20)),
            exit_lookback=int(entry.get("exit_lookback", 10)),
            atr_period=ex.atr_period,
            stop_atr=ex.stop_atr,
            reward_ratio=ex.reward_ratio,
            ema_period=int(entry.get("ema_period", 0)),
        ),
        ex,
    )
