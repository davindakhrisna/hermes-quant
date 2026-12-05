"""Deterministic evaluation gate. It decides whether a rewrite is justified.

The rule is stated in R multiples, not percent equity, so sizing changes never
invalidate a sample. Win rate is never the trigger.
"""
from __future__ import annotations

from dataclasses import dataclass

TARGET_EXPECTANCY_R = 0.15
MIN_PROFIT_FACTOR = 1.3
REVIEW_DRAWDOWN_PCT = 12.0
MIN_SAMPLE = 200


@dataclass(frozen=True)
class Metrics:
    n: int
    expectancy_r: float
    profit_factor: float
    max_drawdown_pct: float
    last_50_expectancy_r: float


def from_rs(rs: list[float]) -> Metrics:
    if not rs:
        return Metrics(0, 0.0, 0.0, 0.0, 0.0)
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r < 0]
    gross_win = sum(wins)
    gross_loss = -sum(losses)
    if gross_loss == 0:
        profit_factor = float("inf") if gross_win > 0 else 0.0
    else:
        profit_factor = gross_win / gross_loss
    equity, peak, worst = 1.0, 1.0, 0.0
    for r in rs:
        equity *= 1 + r / 100
        peak = max(peak, equity)
        worst = max(worst, (peak - equity) / peak * 100)
    tail = rs[-50:]
    return Metrics(
        n=len(rs),
        expectancy_r=sum(rs) / len(rs),
        profit_factor=profit_factor,
        max_drawdown_pct=worst,
        last_50_expectancy_r=sum(tail) / len(tail) if tail else 0.0,
    )


def should_rewrite(metrics: Metrics) -> tuple[bool, str]:
    if metrics.n < MIN_SAMPLE:
        return False, f"insufficient sample ({metrics.n}/{MIN_SAMPLE})"
    if metrics.expectancy_r >= TARGET_EXPECTANCY_R:
        return False, "expectancy at or above target"
    if metrics.profit_factor >= MIN_PROFIT_FACTOR:
        return False, "profit factor at or above target"
    if metrics.max_drawdown_pct <= REVIEW_DRAWDOWN_PCT and metrics.last_50_expectancy_r >= 0:
        return False, "drawdown and recent window within tolerance"
    return True, (
        f"expectancy {metrics.expectancy_r:.3f}R, pf {metrics.profit_factor:.2f}, "
        f"dd {metrics.max_drawdown_pct:.1f}%, last50 {metrics.last_50_expectancy_r:.3f}R"
    )
