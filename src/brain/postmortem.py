"""Enriched 6-class postmortem pass over closed trades.

Every closed trade gets one deterministic SIL category using R-multiple,
actual broker cost drag (commission/swap), news proximity, and VSI regime.
Only regime_shift and logic_bug justify an automated rewrite trigger.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sil import Outcome, classify, proposal

REGIME_LOSS_R = -2.0


def _parse_ts(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw)).astimezone(UTC)
    except ValueError:
        return None


def _news_within_30m(closed_at: datetime | None, news_events: list | None) -> bool:
    if closed_at is None or not news_events:
        return False
    for ev in news_events:
        tier = getattr(ev, "tier", 3)
        at = getattr(ev, "at", None)
        if (
            tier in (1, 2)
            and isinstance(at, datetime)
            and abs((closed_at - at.astimezone(UTC)).total_seconds()) <= 1800
        ):
            return True
    return False


def classify_trade(
    trade: dict,
    news_events: list | None = None,
    vsi_regime: str = "normal",
) -> dict:
    pnl_r = float(trade.get("r_multiple") or 0.0)
    exit_reason = str(trade.get("exit_reason") or "")
    pnl_money = float(trade.get("pnl") or 0.0)
    commission = abs(float(trade.get("commission") or 0.0))
    swap = abs(float(trade.get("swap") or 0.0))

    # Estimate cost/slippage drag in R when money & R are both non-zero
    slippage_r = 0.0
    if abs(pnl_r) > 1e-6 and abs(pnl_money) > 1e-6:
        r_dollars = abs(pnl_money / pnl_r)
        if r_dollars > 0:
            slippage_r = (commission + swap) / r_dollars
    if exit_reason == "execution_error":
        slippage_r = -0.25

    closed_dt = _parse_ts(trade.get("closed_at"))
    near_news = _news_within_30m(closed_dt, news_events)
    logic_bug = exit_reason == "logic_bug" or (
        pnl_r == 0.0 and abs(pnl_money) > 0.0 and exit_reason == "sl/tp"
    )
    regime_shift = pnl_r <= REGIME_LOSS_R or (
        pnl_r <= -0.75 and vsi_regime == "extreme_panic"
    )

    outcome = Outcome(
        pnl_r=pnl_r,
        news_within_30m=near_news,
        slippage_r=slippage_r,
        regime_shift=regime_shift,
        logic_bug=logic_bug,
    )
    category = classify(outcome)
    return proposal(
        outcome,
        category,
        {
            "exit_reason": exit_reason,
            "symbol": trade.get("symbol", ""),
            "vsi_regime": vsi_regime,
            "news_within_30m": near_news,
            "cost_drag_r": round(slippage_r, 4),
            "source": "enriched_r_multiple",
        },
    )


def review(
    client,
    limit: int = 200,
    news_events: list | None = None,
    vsi_regime: str = "normal",
) -> int:
    """Classify trades that have no postmortem yet. Returns how many were new."""
    seen = {row["ticket"] for row in client.postmortems(limit)}
    created = 0
    try:
        rows = client.trades(limit, scope="live")
    except TypeError:
        rows = client.trades(limit)
    for trade in rows:
        ticket = trade.get("ticket", "")
        if not ticket or ticket in seen:
            continue
        result = classify_trade(trade, news_events=news_events, vsi_regime=vsi_regime)
        client.record_postmortem(
            {
                "ticket": ticket,
                "category": result["category"],
                "pnl_r": result["pnl_r"],
                "rewrite_allowed": result["rewrite_allowed"],
                "evidence": result["evidence"],
            }
        )
        seen.add(ticket)
        created += 1
    return created
