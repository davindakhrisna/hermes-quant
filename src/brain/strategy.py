"""Reference intraday strategy: Donchian breakout with an ATR stop."""

from __future__ import annotations

import itertools
import math
from collections import deque
from collections.abc import Sequence

from engine import Bar
from indicators.common import atr_last, atr_series, ema_last, ema_last_at, ema_series
from indicators.technical import rsi_last, rsi_series
from strategies.families import (
    ALL_FAMILIES,
    DVZScoreRegime,
    HTFTrendPullback,
    TechnicalBasic,
    WeeklySniper,
)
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

    def signals(self, bars: Sequence[Bar]) -> list[int]:
        n = len(bars)
        out = [0] * n
        need = max(self.lookback, self.exit_lookback) + 1
        if n < need:
            return out
        high_q: deque[int] = deque()
        low_q: deque[int] = deque()
        for i in range(n):
            j = i - 1
            if j >= 0:
                while high_q and bars[high_q[-1]].high <= bars[j].high:
                    high_q.pop()
                high_q.append(j)
                while low_q and bars[low_q[-1]].low >= bars[j].low:
                    low_q.pop()
                low_q.append(j)
            cutoff = i - self.lookback
            while high_q and high_q[0] < cutoff:
                high_q.popleft()
            while low_q and low_q[0] < cutoff:
                low_q.popleft()
            if i + 1 < need:
                continue
            prior_high = bars[high_q[0]].high
            prior_low = bars[low_q[0]].low
            close = bars[i].close
            side = 0
            if close > prior_high:
                side = 1
            elif close < prior_low:
                side = -1
            if side and self.ema_period > 0:
                trend = ema_last_at(bars, i, self.ema_period)
                if trend > 0 and (
                    (side == 1 and close <= trend) or (side == -1 and close >= trend)
                ):
                    side = 0
            out[i] = side
        return out


class MeanReversion:
    """Fade a close stretched z standard deviations away from its mean."""

    def __init__(
        self,
        period: int = 20,
        z_entry: float = 2.0,
        atr_period: int = 14,
        stop_atr: float = 1.5,
        reward_ratio: float = 1.0,
        trend_ema: int = 0,
        rsi_period: int = 14,
        rsi_buy_max: float = 100.0,
        rsi_sell_min: float = 0.0,
        atr_ratio_cap: float = 0.0,
    ) -> None:
        if period < 5:
            raise ValueError("strategy: mean-reversion period must be >= 5")
        if z_entry <= 0:
            raise ValueError("strategy: z_entry must be > 0")
        if trend_ema < 0 or rsi_period < 2:
            raise ValueError("strategy: invalid mean-reversion filter parameters")
        self.period = period
        self.z_entry = z_entry
        self.atr_period = atr_period
        self.stop_atr = stop_atr
        self.reward_ratio = reward_ratio
        self.trend_ema = trend_ema
        self.rsi_period = rsi_period
        self.rsi_buy_max = rsi_buy_max
        self.rsi_sell_min = rsi_sell_min
        self.atr_ratio_cap = atr_ratio_cap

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
        side = 0
        if z_score <= -self.z_entry:
            side = 1
        elif z_score >= self.z_entry:
            side = -1
        if side == 0:
            return 0
        if self.trend_ema > 0:
            trend = ema_last([float(bar.close) for bar in bars], self.trend_ema)
            if trend > 0 and (
                (side == 1 and bars[-1].close < trend)
                or (side == -1 and bars[-1].close > trend)
            ):
                return 0
        if self.rsi_buy_max < 100.0 or self.rsi_sell_min > 0.0:
            rsi = rsi_last([float(bar.close) for bar in bars], self.rsi_period)
            if not math.isfinite(rsi):
                return 0
            if side == 1 and rsi > self.rsi_buy_max:
                return 0
            if side == -1 and rsi < self.rsi_sell_min:
                return 0
        if self.atr_ratio_cap > 0:
            fast_atr = atr_last(bars, 14)
            slow_atr = atr_last(bars, 96)
            if slow_atr > 0 and fast_atr / slow_atr >= self.atr_ratio_cap:
                return 0
        return side

    def signals(self, bars: Sequence[Bar]) -> list[int]:
        n = len(bars)
        out = [0] * n
        if n <= self.period:
            return out
        closes = [float(bar.close) for bar in bars]
        trend = ema_series(closes, self.trend_ema) if self.trend_ema > 0 else []
        use_rsi = self.rsi_buy_max < 100.0 or self.rsi_sell_min > 0.0
        rsi = rsi_series(closes, self.rsi_period) if use_rsi else []
        use_vol = self.atr_ratio_cap > 0
        if use_vol:
            fast_atr = atr_series(bars, 14)
            slow_atr = atr_series(bars, 96)
        window_sum = sum(closes[1 : self.period + 1])
        window_sq = sum(c * c for c in closes[1 : self.period + 1])
        for i in range(self.period, n):
            if i > self.period:
                window_sum += closes[i] - closes[i - self.period]
                window_sq += closes[i] * closes[i] - closes[i - self.period] ** 2
            mean = window_sum / self.period
            variance = max(0.0, window_sq / self.period - mean * mean)
            if variance <= 0.0:
                continue
            z_score = (closes[i] - mean) / variance**0.5
            side = 0
            if z_score <= -self.z_entry:
                side = 1
            elif z_score >= self.z_entry:
                side = -1
            if side == 0:
                continue
            if (
                self.trend_ema > 0
                and trend[i] > 0
                and (
                    (side == 1 and closes[i] < trend[i])
                    or (side == -1 and closes[i] > trend[i])
                )
            ):
                continue
            if use_rsi:
                if not math.isfinite(rsi[i]):
                    continue
                if side == 1 and rsi[i] > self.rsi_buy_max:
                    continue
                if side == -1 and rsi[i] < self.rsi_sell_min:
                    continue
            if (
                use_vol
                and slow_atr[i] > 0
                and fast_atr[i] / slow_atr[i] >= self.atr_ratio_cap
            ):
                continue
            out[i] = side
        return out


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

    def signals(self, bars: Sequence[Bar]) -> list[int]:
        n = len(bars)
        out = [0] * n
        if n < self.slow + 2:
            return out
        trs = [0.0] * n
        for i in range(1, n):
            prev = bars[i - 1]
            cur = bars[i]
            trs[i] = max(
                cur.high - cur.low,
                abs(cur.high - prev.close),
                abs(cur.low - prev.close),
            )
        tr_sum = sum(trs[1 : self.atr_period + 1])
        for i in range(n):
            if i >= self.atr_period + 1:
                tr_sum += trs[i] - trs[i - self.atr_period]
            if i < self.slow + 1:
                continue
            atr = tr_sum / self.atr_period if self.atr_period > 0 else 0.0
            if (
                self.min_atr_ratio > 0
                and bars[i].close > 0
                and atr / bars[i].close < self.min_atr_ratio
            ):
                continue
            fast_now = ema_last_at(bars, i, self.fast)
            slow_now = ema_last_at(bars, i, self.slow)
            fast_prev = ema_last_at(bars, i - 1, self.fast)
            slow_prev = ema_last_at(bars, i - 1, self.slow)
            if fast_prev <= slow_prev and fast_now > slow_now:
                out[i] = 1
            elif fast_prev >= slow_prev and fast_now < slow_now:
                out[i] = -1
        return out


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
    if family == "technical-basic":
        return _attach_exit_spec(
            TechnicalBasic(
                ema_fast=int(entry.get("ema_fast", 12)),
                ema_slow=int(entry.get("ema_slow", 26)),
                adx_period=int(entry.get("adx_period", 14)),
                adx_threshold=float(entry.get("adx_threshold", 25.0)),
                bb_window=int(entry.get("bb_window", 20)),
                bb_std=float(entry.get("bb_std", 2.0)),
                rsi_period=int(entry.get("rsi_period", 14)),
                rsi_oversold=float(entry.get("rsi_oversold", 30.0)),
                rsi_overbought=float(entry.get("rsi_overbought", 70.0)),
                obv_ma_period=int(entry.get("obv_ma_period", 20)),
                volume_filter=bool(entry.get("volume_filter", True)),
                regime_filter=spec.regime_filter,
                exit_spec=ex,
            ),
            ex,
        )
    if family == "mean-reversion":
        return _attach_exit_spec(
            MeanReversion(
                period=int(entry.get("period", 20)),
                z_entry=float(entry.get("z_entry", 2.0)),
                atr_period=ex.atr_period,
                stop_atr=ex.stop_atr,
                reward_ratio=ex.reward_ratio,
                trend_ema=int(entry.get("trend_ema", 0)),
                rsi_period=int(entry.get("rsi_period", 14)),
                rsi_buy_max=float(entry.get("rsi_buy_max", 100.0)),
                rsi_sell_min=float(entry.get("rsi_sell_min", 0.0)),
                atr_ratio_cap=float(entry.get("atr_ratio_cap", 0.0)),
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
    if family == "weekly-sniper":
        return WeeklySniper(
            trend_ema=int(entry.get("trend_ema", 200)),
            fast_ema=int(entry.get("fast_ema", 20)),
            rsi_period=int(entry.get("rsi_period", 14)),
            rsi_pullback_max=float(entry.get("rsi_pullback_max", 45.0)),
            atr_ratio_cap=float(entry.get("atr_ratio_cap", 0.0)),
            regime_filter=spec.regime_filter,
            exit_spec=ex,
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
