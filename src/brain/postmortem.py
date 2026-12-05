"""Postmortem pass over closed trades.

Every closed trade gets exactly one category. Most losses are variance and stay
NORMAL; only a loss far beyond the configured risk is treated as a regime shift,
which is the sole automated path that may justify a rewrite proposal.
"""
from __future__ import annotations

from sil import Outcome, classify, proposal

# A stop is one R by construction. Losing much more than that means the exit
# gapped or slipped past the stop, which is evidence about the regime, not
# about the entry logic.
REGIME_LOSS_R = -2.0


def classify_trade(trade: dict) -> dict:
    pnl_r = float(trade.get("r_multiple") or 0)
    outcome = Outcome(pnl_r=pnl_r, regime_shift=pnl_r <= REGIME_LOSS_R)
    category = classify(outcome)
    return proposal(outcome, category, {
        "exit_reason": trade.get("exit_reason", ""),
        "symbol": trade.get("symbol", ""),
        "source": "r_multiple",
    })


def review(client, limit: int = 200) -> int:
    """Classify trades that have no postmortem yet. Returns how many were new."""
    seen = {row["ticket"] for row in client.postmortems(limit)}
    created = 0
    for trade in client.trades(limit):
        ticket = trade.get("ticket", "")
        if not ticket or ticket in seen:
            continue
        result = classify_trade(trade)
        client.record_postmortem({
            "ticket": ticket,
            "category": result["category"],
            "pnl_r": result["pnl_r"],
            "rewrite_allowed": result["rewrite_allowed"],
            "evidence": result["evidence"],
        })
        seen.add(ticket)
        created += 1
    return created
