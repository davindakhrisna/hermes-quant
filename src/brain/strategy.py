"""Reference intraday strategy: Donchian breakout with an ATR stop."""
from __future__ import annotations

from typing import Sequence

from engine import Bar


class DonchianBreakout:
    def __init__(self, lookback: int = 20, exit_lookback: int = 10, atr_period: int = 14,
                 stop_atr: float = 1.5, reward_ratio: float = 2.0, ema_period: int = 0) -> None:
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
        window = bars[-self.atr_period - 1:]
        if len(window) < 2:
            return 0.0
        ranges = []
        for previous, current in zip(window, window[1:]):
            ranges.append(max(current.high - current.low,
                              abs(current.high - previous.close),
                              abs(current.low - previous.close)))
        return sum(ranges) / len(ranges) if ranges else 0.0

    def stop_distance(self, bars: Sequence[Bar]) -> float:
        return self._atr(bars) * self.stop_atr

    def _ema(self, bars: Sequence[Bar]) -> float:
        if self.ema_period <= 0 or len(bars) < self.ema_period + 1:
            return 0.0
        window = bars[-self.ema_period - 1:]
        weight = 2.0 / (self.ema_period + 1)
        value = window[0].close
        for bar in window[1:]:
            value = bar.close * weight + value * (1.0 - weight)
        return value

    def signal(self, bars: Sequence[Bar]) -> int:
        if len(bars) < max(self.lookback, self.exit_lookback) + 1:
            return 0
        history = bars[-self.lookback - 1:-1]
        prior_high = max(b.high for b in history)
        prior_low = min(b.low for b in history)
        close = bars[-1].close
        recent_low = min(b.low for b in bars[-self.exit_lookback - 1:-1])
        recent_high = max(b.high for b in bars[-self.exit_lookback - 1:-1])
        side = 0
        if close > prior_high:
            side = 1
        elif close < prior_low:
            side = -1
        if side and self.ema_period > 0:
            trend = self._ema(bars)
            if trend > 0 and ((side == 1 and close <= trend) or (side == -1 and close >= trend)):
                side = 0
        if side:
            return side
        if close < recent_low:
            return 0
        if close > recent_high:
            return 0
        return 0


class MeanReversion:
    """Fade a close stretched z standard deviations away from its mean."""

    def __init__(self, period: int = 20, z_entry: float = 2.0, atr_period: int = 14,
                 stop_atr: float = 1.5, reward_ratio: float = 1.0) -> None:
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
        window = bars[-self.atr_period - 1:]
        if len(window) < 2:
            return 0.0
        ranges = []
        for previous, current in zip(window, window[1:]):
            ranges.append(max(current.high - current.low,
                              abs(current.high - previous.close),
                              abs(current.low - previous.close)))
        return sum(ranges) / len(ranges) if ranges else 0.0

    def stop_distance(self, bars: Sequence[Bar]) -> float:
        return self._atr(bars) * self.stop_atr

    def signal(self, bars: Sequence[Bar]) -> int:
        if len(bars) < self.period + 1:
            return 0
        window = bars[-self.period:]
        closes = [bar.close for bar in window]
        mean = sum(closes) / len(closes)
        variance = sum((close - mean) ** 2 for close in closes) / len(closes)
        if variance <= 0:
            return 0
        z_score = (bars[-1].close - mean) / variance ** 0.5
        if z_score <= -self.z_entry:
            return 1
        if z_score >= self.z_entry:
            return -1
        return 0


class ScalpMomentum:
    """Fast/slow EMA crossover with an ATR stop, built for M1 and M5."""

    def __init__(self, fast: int = 5, slow: int = 15, atr_period: int = 14,
                 stop_atr: float = 1.0, reward_ratio: float = 1.0,
                 min_atr_ratio: float = 0.0) -> None:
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
        window = bars[-self.atr_period - 1:]
        if len(window) < 2:
            return 0.0
        ranges = []
        for previous, current in zip(window, window[1:]):
            ranges.append(max(current.high - current.low,
                              abs(current.high - previous.close),
                              abs(current.low - previous.close)))
        return sum(ranges) / len(ranges) if ranges else 0.0

    def stop_distance(self, bars: Sequence[Bar]) -> float:
        return self._atr(bars) * self.stop_atr

    def _ema(self, bars: Sequence[Bar], period: int) -> float:
        if len(bars) < period + 1:
            return 0.0
        window = bars[-period - 1:]
        weight = 2.0 / (period + 1)
        value = window[0].close
        for bar in window[1:]:
            value = bar.close * weight + value * (1.0 - weight)
        return value

    def signal(self, bars: Sequence[Bar]) -> int:
        if len(bars) < self.slow + 2:
            return 0
        if self.min_atr_ratio > 0 and bars[-1].close > 0:
            if self._atr(bars) / bars[-1].close < self.min_atr_ratio:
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


def make_strategy(params: dict | None, family: str = "donchian-breakout"):
    """Build the strategy family from immutable workspace parameters."""
    params = params or {}
    if family == "mean-reversion":
        return MeanReversion(
            period=int(params.get("period", 20)),
            z_entry=float(params.get("z_entry", 2.0)),
            stop_atr=float(params.get("stop_atr", 1.5)),
            reward_ratio=float(params.get("reward_ratio", 1.0)),
        )
    if family == "scalp-momentum":
        return ScalpMomentum(
            fast=int(params.get("fast", 5)),
            slow=int(params.get("slow", 15)),
            stop_atr=float(params.get("stop_atr", 1.0)),
            reward_ratio=float(params.get("reward_ratio", 1.0)),
            min_atr_ratio=float(params.get("min_atr_ratio", 0.0)),
        )
    """Build the strategy family from immutable workspace parameters."""
    params = params or {}
    if family == "mean-reversion":
        return MeanReversion(
            period=int(params.get("period", 20)),
            z_entry=float(params.get("z_entry", 2.0)),
            stop_atr=float(params.get("stop_atr", 1.5)),
            reward_ratio=float(params.get("reward_ratio", 1.0)),
        )
    return DonchianBreakout(
        lookback=int(params.get("lookback", 20)),
        stop_atr=float(params.get("stop_atr", 1.5)),
        reward_ratio=float(params.get("reward_ratio", 2.0)),
        ema_period=int(params.get("ema_period", 0)),
    )