"""Shared deterministic simulation helpers for replay gate and paper tracks.

Both the historical replay gate and the continuous realtime paper track run the
same strategy/execution engine with the account-profile guardrails, so there is
no second execution model that can drift from the live risk contract.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from engine import Bar, Costs, Result, run
from indicators.common import atr_last
from strategies.spec import parse_strategy_spec
from strategy import make_strategy

TIER1_LEAD = 120 * 60
TIER2_LEAD = 30 * 60
COOLDOWN = 30 * 60
TIER1_VOL_EXTRA = 60 * 60
VOLATILITY_LIMIT = 1.5


def _to_bars(rows: list[dict]) -> list[Bar]:
    return [
        Bar(
            ts=int(r["ts"]),
            open=float(r["open"]),
            high=float(r["high"]),
            low=float(r["low"]),
            close=float(r["close"]),
            volume=int(r.get("volume", 0)),
        )
        for r in rows
    ]


def _parse_ts(raw) -> int:
    if isinstance(raw, (int, float)):
        return int(raw)
    value = str(raw or "").strip()
    if not value:
        raise ValueError("timestamp is required")
    if value.lstrip("-").isdigit():
        return int(value)
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp())


def live_costs(client, symbol: str) -> Costs:
    spread = 0.0
    tick_size = 0.0
    tick_value = 0.0
    swap_est = 0.0
    commission = 0.0
    try:
        tick = client.price(symbol)
        spread = max(0.0, float(tick["ask"]) - float(tick["bid"]))
    except (OSError, ValueError, KeyError, RuntimeError):
        spread = 0.0
    try:
        info = client.symbol(symbol)
        tick_size = float(info.get("tick_size") or 0.0)
        tick_value = float(info.get("tick_value") or 0.0)
        commission = abs(float(info.get("commission") or 0.0))
        raw_swap = max(
            abs(float(info.get("swap_long") or 0.0)),
            abs(float(info.get("swap_short") or 0.0)),
        )
        if raw_swap > 0 and tick_value > 0:
            swap_est = round(0.25 * raw_swap * tick_value, 4)
    except (OSError, ValueError, KeyError, RuntimeError):
        pass
    return Costs(
        spread=spread,
        commission=commission,
        swap=swap_est,
        tick_size=tick_size,
        tick_value=tick_value,
    )


def _nth_sunday_utc(year: int, month: int, nth: int, hour_utc: int) -> datetime:
    first = datetime(year, month, 1, tzinfo=UTC)
    days = (6 - first.weekday()) % 7
    day = 1 + days + (nth - 1) * 7
    return datetime(year, month, day, hour_utc, tzinfo=UTC)


def _et_parts(ts: int) -> tuple[int, int, int]:
    """Return (weekday Mon=0, hour, minute) in America/New_York without tzdata."""
    utc_dt = datetime.fromtimestamp(int(ts), tz=UTC)
    year = utc_dt.year
    dst_start = _nth_sunday_utc(year, 3, 2, 7)  # 02:00 EST -> 07:00 UTC
    dst_end = _nth_sunday_utc(year, 11, 1, 6)  # 02:00 EDT -> 06:00 UTC
    offset_hours = 4 if dst_start <= utc_dt < dst_end else 5
    local = utc_dt - timedelta(hours=offset_hours)
    return local.weekday(), local.hour, local.minute


def schedule_block_entry(
    ts: int, no_weekend_holding: bool, no_overnight_holding: bool
) -> bool:
    if not no_weekend_holding and not no_overnight_holding:
        return False
    weekday, hour, minute = _et_parts(ts)
    mins = hour * 60 + minute
    if no_weekend_holding:
        if weekday == 4 and mins >= 16 * 60:
            return True
        if weekday == 5:
            return True
        if weekday == 6 and mins < 17 * 60:
            return True
    return bool(no_overnight_holding and 16 * 60 <= mins < 18 * 60)


def schedule_should_flatten(
    ts: int, no_weekend_holding: bool, no_overnight_holding: bool
) -> bool:
    week_end, hour, minute = _et_parts(ts)
    mins = hour * 60 + minute
    if no_weekend_holding:
        if week_end == 4 and mins >= 16 * 60 + 45:
            return True
        if week_end == 5:
            return True
        if week_end == 6 and mins < 17 * 60:
            return True
    return bool(no_overnight_holding and 16 * 60 + 45 <= mins < 18 * 60)


def news_blackout_windows(
    events: Sequence[dict], bars: Sequence[Bar] = ()
) -> list[tuple[int, int]]:
    intervals: list[tuple[int, int]] = []
    bar_ts = [b.ts for b in bars]
    for ev in events:
        tier = int(ev.get("tier") or 0)
        if tier not in (1, 2):
            continue
        raw_ts = ev.get("ts")
        at = int(raw_ts) if raw_ts is not None else _parse_ts(ev.get("event_at"))
        lead = TIER1_LEAD if tier == 1 else TIER2_LEAD
        start = at - lead
        end = at + COOLDOWN
        if tier == 1 and bar_ts:
            idx = bisect_right(bar_ts, end) - 1
            if idx >= 20:
                window = bars[max(0, idx - 39) : idx + 1]
                fast = atr_last(window, 5)
                slow = atr_last(window, 20)
                if slow > 0 and (fast / slow) >= VOLATILITY_LIMIT:
                    end = at + COOLDOWN + TIER1_VOL_EXTRA
        intervals.append((start, end))
    if not intervals:
        return []
    intervals.sort()
    merged = [intervals[0]]
    for start, end in intervals[1:]:
        last_start, last_end = merged[-1]
        if start <= last_end:
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    return merged


def effective_risk_pct(workspace: dict, profile: dict) -> float:
    params = workspace.get("params") or {}
    requested = 0.25
    try:
        raw = float(params.get("risk_pct", 0) or 0)
        if raw > 0:
            requested = raw
    except (TypeError, ValueError):
        requested = 0.25
    cap = float(profile.get("max_risk_pct") or 0)
    return min(requested, cap) if cap > 0 else requested


def simulate(
    workspace: dict,
    profile: dict,
    bars: Sequence[Bar],
    costs: Costs,
    *,
    start_ts: int,
    window_end_ts: int | None = None,
    max_trades: int = 0,
    news_windows: Sequence[tuple[int, int]] = (),
    macro_series: Sequence[dict | None] | None = None,
    initial_equity: float = 10_000.0,
    ignore_weekend_holding: bool = False,
    ignore_overnight_holding: bool = False,
) -> Result:
    family = str(workspace.get("strategy_family") or "donchian-breakout")
    params = workspace.get("params") or {}
    strategy = make_strategy(params, family)
    spec = parse_strategy_spec(params, family)
    risk_pct = effective_risk_pct(workspace, profile)
    no_weekend = (
        False if ignore_weekend_holding else bool(profile.get("no_weekend_holding"))
    )
    no_overnight = (
        False if ignore_overnight_holding else bool(profile.get("no_overnight_holding"))
    )

    def block_entry(ts: int) -> bool:
        return schedule_block_entry(ts, no_weekend, no_overnight)

    def force_exit(ts: int) -> bool:
        return schedule_should_flatten(ts, no_weekend, no_overnight)

    replay_guardrails = dict(profile)
    if max_trades > 0:
        replay_guardrails["profit_target_pct"] = 0.0
    return run(
        bars,
        strategy,
        costs,
        initial_equity=initial_equity,
        risk_pct=risk_pct,
        session_start_utc=str(workspace.get("session_start_utc") or ""),
        session_end_utc=str(workspace.get("session_end_utc") or ""),
        macro_bias_series=macro_series,
        macro_bias_mode=spec.regime_filter.macro_bias_mode,
        macro_bias_threshold=spec.regime_filter.macro_bias_threshold,
        trade_start_ts=start_ts,
        window_end_ts=window_end_ts,
        max_trades=max_trades,
        max_trades_per_day=spec.max_trades_per_day,
        guardrails=replay_guardrails,
        news_windows=news_windows,
        block_entry_fn=block_entry,
        force_exit_fn=force_exit,
    )


def trade_payload(
    result: Result, symbol: str, start_ts: int, exit_reason: str = "replay"
) -> list[dict]:
    trades = []
    for trade in result.trades:
        if trade.entry_ts <= start_ts:
            continue
        trades.append(
            {
                "symbol": symbol,
                "side": "buy" if trade.side > 0 else "sell",
                "open_price": round(trade.entry, 6),
                "close_price": round(trade.exit, 6),
                "r_multiple": round(trade.r_multiple, 6),
                "gross_r_multiple": round(
                    getattr(trade, "gross_r_multiple", trade.r_multiple), 6
                ),
                "exit_reason": exit_reason,
                "opened_at": int(trade.entry_ts),
                "closed_at": int(trade.exit_ts),
            }
        )
    return trades
