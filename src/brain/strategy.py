"""Reference intraday strategy: Donchian breakout with an ATR stop."""
from __future__ import annotations

from typing import Sequence

from engine import Bar


class DonchianBreakout:
    def __init__(self, lookback: int = 20, exit_lookback: int = 10, atr_period: int = 14,
                 stop_atr: float = 1.5, reward_ratio: float = 2.0) -> None:
        if lookback < 2 or exit_lookback < 2:
            raise ValueError("strategy: lookbacks must be >= 2")
        self.lookback = lookback
        self.exit_lookback = exit_lookback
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
        if len(bars) < max(self.lookback, self.exit_lookback) + 1:
            return 0
        history = bars[-self.lookback - 1:-1]
        prior_high = max(b.high for b in history)
        prior_low = min(b.low for b in history)
        close = bars[-1].close
        recent_low = min(b.low for b in bars[-self.exit_lookback - 1:-1])
        recent_high = max(b.high for b in bars[-self.exit_lookback - 1:-1])
        if close > prior_high:
            return 1
        if close < prior_low:
            return -1
        if close < recent_low:
            return 0
        if close > recent_high:
            return 0
        return 0
