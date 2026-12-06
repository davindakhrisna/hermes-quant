"""Autonomous RSI subpackage (pull-based orchestrator + legacy compatibility)."""

from rsi.legacy import (
    best_candidate,
    candidates,
    preferred_family,
    run,
    sandbox,
    should_improve,
    win_rate,
)
from rsi.market_snapshot import build_market_snapshot
from rsi.orchestrator import evaluate_rsi_trigger, propose_draft_via_gate

__all__ = [
    "best_candidate",
    "build_market_snapshot",
    "candidates",
    "evaluate_rsi_trigger",
    "preferred_family",
    "propose_draft_via_gate",
    "run",
    "sandbox",
    "should_improve",
    "win_rate",
]
