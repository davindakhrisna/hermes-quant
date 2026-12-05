"""Self-improvement loop: classify an outcome before proposing any rewrite.

A loss is not automatically a bug. Most losses are variance and must not trigger
a strategy rewrite; only a regime shift or a logic bug justifies one.
"""
from __future__ import annotations

from dataclasses import dataclass

NORMAL = "normal_variance"
NEWS = "news_shock"
SLIPPAGE = "liquidity_slippage"
EXECUTION = "execution_error"
REGIME = "regime_shift"
LOGIC = "logic_bug"

CATEGORIES = (NORMAL, NEWS, SLIPPAGE, EXECUTION, REGIME, LOGIC)
REWRITE_CATEGORIES = frozenset({REGIME, LOGIC})


@dataclass(frozen=True)
class Outcome:
    pnl_r: float
    news_within_30m: bool = False
    slippage_r: float = 0.0
    regime_shift: bool = False
    logic_bug: bool = False


def classify(outcome: Outcome) -> str:
    if outcome.logic_bug:
        return LOGIC
    if outcome.regime_shift:
        return REGIME
    if outcome.news_within_30m:
        return NEWS
    if outcome.slippage_r >= 0.1:
        return SLIPPAGE
    if abs(outcome.slippage_r) > 0 and outcome.pnl_r < 0 and outcome.slippage_r < 0:
        return EXECUTION
    return NORMAL


def rewrite_allowed(category: str) -> bool:
    return category in REWRITE_CATEGORIES


def proposal(outcome: Outcome, category: str, evidence: dict) -> dict:
    return {
        "category": category,
        "pnl_r": outcome.pnl_r,
        "rewrite_allowed": rewrite_allowed(category),
        "evidence": evidence,
    }
