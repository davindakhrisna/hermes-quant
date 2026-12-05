"""Deterministic bar-close backtest engine.

Rules that keep it honest:
- a signal is decided at the close of bar i and filled at the open of bar i+1;
- spread is paid on entry and exit, commission per lot on entry and exit;
- when a bar touches both stop and target, the stop wins (pessimistic);
- no future bar is ever read to decide a signal.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence


@dataclass(frozen=True)
class Bar:
    ts: int
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class Costs:
    spread: float = 0.0          # price units, charged on entry and exit
    commission: float = 0.0      # account currency per lot per side
    lot: float = 1.0


@dataclass
class Trade:
    entry_ts: int
    exit_ts: int
    side: int                    # 1 long, -1 short
    entry: float
    exit: float
    stop: float
    target: float
    r_multiple: float
    costs: float


@dataclass
class Result:
    trades: list[Trade] = field(default_factory=list)
    equity: list[float] = field(default_factory=list)

    @property
    def wins(self) -> int:
        return sum(1 for t in self.trades if t.r_multiple > 0)

    @property
    def win_rate(self) -> float:
        return 100.0 * self.wins / len(self.trades) if self.trades else 0.0

    @property
    def expectancy_r(self) -> float:
        return sum(t.r_multiple for t in self.trades) / len(self.trades) if self.trades else 0.0

    @property
    def profit_factor(self) -> float:
        gross_win = sum(t.r_multiple for t in self.trades if t.r_multiple > 0)
        gross_loss = -sum(t.r_multiple for t in self.trades if t.r_multiple < 0)
        if gross_loss == 0:
            return float("inf") if gross_win > 0 else 0.0
        return gross_win / gross_loss

    @property
    def max_drawdown_pct(self) -> float:
        peak = 0.0
        worst = 0.0
        for value in self.equity:
            peak = max(peak, value)
            if peak > 0:
                worst = max(worst, (peak - value) / peak * 100.0)
        return worst


def _signal_series(bars: Sequence[Bar], strategy) -> list[int]:
    """Signals are produced with only bars[0..i] visible."""
    out: list[int] = [0] * len(bars)
    for i in range(len(bars)):
        out[i] = strategy.signal(bars[: i + 1])
    return out


def run(bars: Sequence[Bar], strategy, costs: Costs, initial_equity: float = 10_000.0) -> Result:
    if len(bars) < 3:
        raise ValueError("engine: need at least 3 bars")
    signals = _signal_series(bars, strategy)
    result = Result()
    equity = initial_equity
    result.equity.append(equity)

    position: dict | None = None
    for i in range(len(bars) - 1):
        nxt = bars[i + 1]
        want = signals[i]

        if position is not None:
            filled = position
            hit_stop = (nxt.low <= filled["stop"]) if filled["side"] == 1 else (nxt.high >= filled["stop"])
            hit_target = (nxt.high >= filled["target"]) if filled["side"] == 1 else (nxt.low <= filled["target"])
            exit_price = None
            if hit_stop:
                exit_price = filled["stop"]
            elif hit_target:
                exit_price = filled["target"]
            elif want == -filled["side"]:
                exit_price = nxt.open
            if exit_price is not None:
                spread_cost = costs.spread * costs.lot
                gross = (exit_price - filled["entry"]) * filled["side"]
                net = gross - spread_cost - costs.commission
                risk = abs(filled["entry"] - filled["stop"])
                r = net / risk if risk else 0.0
                equity += net
                result.trades.append(
                    Trade(
                        entry_ts=filled["ts"], exit_ts=nxt.ts, side=filled["side"],
                        entry=filled["entry"], exit=exit_price,
                        stop=filled["stop"], target=filled["target"],
                        r_multiple=r, costs=spread_cost + costs.commission,
                    )
                )
                result.equity.append(equity)
                position = None
                continue

        if position is None and want in (1, -1) and strategy.stop_distance(bars[: i + 1]) > 0:
            stop_distance = strategy.stop_distance(bars[: i + 1])
            entry = nxt.open + costs.spread / 2 * want
            position = {
                "side": want,
                "ts": nxt.ts,
                "entry": entry,
                "stop": entry - stop_distance * want,
                "target": entry + strategy.reward_ratio * stop_distance * want,
            }
    return result
