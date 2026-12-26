"""Shared deterministic simulation helpers for replay gate and paper tracks.

Both the historical replay gate and the continuous realtime paper track run the
same strategy/execution engine with the account-profile guardrails, so there is
no second execution model that can drift from the live risk contract.
"""

from __future__ import annotations

import itertools
import math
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


class CostsUnavailable(RuntimeError):
    pass


def _number(
    value, label: str, *, positive: bool = False, nonnegative: bool = False
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CostsUnavailable(f"costs: {label} must be numeric")
    try:
        number = float(value)
    except (OverflowError, ValueError) as exc:
        raise CostsUnavailable(f"costs: {label} must be finite") from exc
    if not math.isfinite(number):
        raise CostsUnavailable(f"costs: {label} must be finite")
    if positive and number <= 0:
        raise CostsUnavailable(f"costs: {label} must be positive")
    if nonnegative and number < 0:
        raise CostsUnavailable(f"costs: {label} must be >= 0")
    return number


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


def costs_from_payloads(symbol: str, tick, info) -> Costs:
    if not str(symbol or "").strip():
        raise CostsUnavailable("costs: symbol is required")
    if not isinstance(tick, dict):
        raise CostsUnavailable(f"price payload invalid for {symbol}")
    bid = _number(tick.get("bid"), "bid", positive=True)
    ask = _number(tick.get("ask"), "ask", positive=True)
    if ask < bid:
        raise CostsUnavailable(f"crossed quote for {symbol}: bid={bid} ask={ask}")
    spread = max(0.0, ask - bid)
    if not isinstance(info, dict):
        raise CostsUnavailable(f"symbol payload invalid for {symbol}")
    tick_size = _number(info.get("tick_size"), "tick_size", positive=True)
    tick_value = _number(info.get("tick_value"), "tick_value", positive=True)
    raw_commission = info.get("commission", 0.0)
    commission = abs(
        _number(0.0 if raw_commission is None else raw_commission, "commission")
    )
    raw_swap_long = info.get("swap_long", 0.0)
    raw_swap_short = info.get("swap_short", 0.0)
    swap_long = _number(0.0 if raw_swap_long is None else raw_swap_long, "swap_long")
    swap_short = _number(
        0.0 if raw_swap_short is None else raw_swap_short, "swap_short"
    )
    raw_swap = max(abs(swap_long), abs(swap_short))
    swap_est = round(0.25 * raw_swap * tick_value, 4) if raw_swap > 0 else 0.0
    if not math.isfinite(swap_est) or not math.isfinite(spread):
        raise CostsUnavailable("costs: non-finite derived cost")
    return Costs(
        spread=spread,
        commission=commission,
        swap=swap_est,
        tick_size=tick_size,
        tick_value=tick_value,
    )


def live_costs(client, symbol: str) -> Costs:
    if not str(symbol or "").strip():
        raise CostsUnavailable("costs: symbol is required")
    try:
        tick = client.price(symbol)
    except (OSError, ValueError, KeyError, RuntimeError, TypeError) as exc:
        raise CostsUnavailable(f"price unavailable for {symbol}: {exc}") from exc
    try:
        info = client.symbol(symbol)
    except (OSError, ValueError, KeyError, RuntimeError, TypeError) as exc:
        raise CostsUnavailable(f"symbol info unavailable for {symbol}: {exc}") from exc
    return costs_from_payloads(symbol, tick, info)


def _nth_sunday_utc(year: int, month: int, nth: int, hour_utc: int) -> datetime:
    first = datetime(year, month, 1, tzinfo=UTC)
    days = (6 - first.weekday()) % 7
    day = 1 + days + (nth - 1) * 7
    return datetime(year, month, day, hour_utc, tzinfo=UTC)


def _et_datetime(ts: int) -> datetime:
    utc_dt = datetime.fromtimestamp(int(ts), tz=UTC)
    year = utc_dt.year
    dst_start = _nth_sunday_utc(year, 3, 2, 7)  # 02:00 EST -> 07:00 UTC
    dst_end = _nth_sunday_utc(year, 11, 1, 6)  # 02:00 EDT -> 06:00 UTC
    offset_hours = 4 if dst_start <= utc_dt < dst_end else 5
    return utc_dt - timedelta(hours=offset_hours)


def _et_parts(ts: int) -> tuple[int, int, int]:
    """Return (weekday Mon=0, hour, minute) in America/New_York without tzdata."""
    local = _et_datetime(ts)
    return local.weekday(), local.hour, local.minute


def _easter_sunday(year: int) -> tuple[int, int]:
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    el = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * el) // 451
    month = (h + el - 7 * m + 114) // 31
    day = ((h + el - 7 * m + 114) % 31) + 1
    return month, day


def _observed_date(year: int, month: int, day: int) -> datetime:
    dt = datetime(year, month, day, tzinfo=UTC)
    if dt.weekday() == 5:
        return dt - timedelta(days=1)
    if dt.weekday() == 6:
        return dt + timedelta(days=1)
    return dt


def _nth_weekday(year: int, month: int, weekday: int, nth: int) -> datetime:
    first = datetime(year, month, 1, tzinfo=UTC)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (nth - 1) * 7)


def _last_weekday(year: int, month: int, weekday: int) -> datetime:
    next_month = (
        datetime(year + 1, 1, 1, tzinfo=UTC)
        if month == 12
        else datetime(year, month + 1, 1, tzinfo=UTC)
    )
    last = next_month - timedelta(days=1)
    offset = (last.weekday() - weekday) % 7
    return last - timedelta(days=offset)


def _us_market_holiday_kind(local_dt: datetime) -> tuple[str, int]:
    """Return (kind, close_mins_et) for US/CME holiday dates: ('full', 0), ('early', 780), or ('', 0)."""
    y = local_dt.year
    day = datetime(y, local_dt.month, local_dt.day, tzinfo=UTC)
    em, ed = _easter_sunday(y)
    good_friday = datetime(y, em, ed, tzinfo=UTC) - timedelta(days=2)

    if (
        day == _observed_date(y, 1, 1)
        or day == _observed_date(y + 1, 1, 1)
        or day == good_friday
        or day == _observed_date(y, 7, 4)
        or day == _observed_date(y, 12, 25)
    ):
        return "full", 0

    thanksgiving = _nth_weekday(y, 11, 3, 4)
    if (
        day == _nth_weekday(y, 1, 0, 3)
        or day == _nth_weekday(y, 2, 0, 3)
        or day == _last_weekday(y, 5, 0)
        or day == _observed_date(y, 6, 19)
        or (local_dt.month == 7 and local_dt.day == 3 and local_dt.weekday() <= 3)
        or day == _nth_weekday(y, 9, 0, 1)
        or day == thanksgiving
        or day == thanksgiving + timedelta(days=1)
        or (local_dt.month == 12 and local_dt.day == 24 and local_dt.weekday() <= 3)
    ):
        return "early", 13 * 60
    return "", 0


def schedule_block_entry(
    ts: int, no_weekend_holding: bool, no_overnight_holding: bool
) -> bool:
    if not no_weekend_holding and not no_overnight_holding:
        return False
    local = _et_datetime(ts)
    weekday, hour, minute = local.weekday(), local.hour, local.minute
    mins = hour * 60 + minute
    h_kind, close_mins = _us_market_holiday_kind(local)
    if h_kind == "full" and mins < 18 * 60:
        return True
    if h_kind == "early" and (close_mins - 60) <= mins < 18 * 60:
        return True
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
    if not no_weekend_holding and not no_overnight_holding:
        return False
    local = _et_datetime(ts)
    week_end, hour, minute = local.weekday(), local.hour, local.minute
    mins = hour * 60 + minute
    h_kind, close_mins = _us_market_holiday_kind(local)
    if h_kind == "full" and mins < 18 * 60:
        return True
    if h_kind == "early" and (close_mins - 15) <= mins < 18 * 60:
        return True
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
    bar_ts = [int(b.ts) for b in bars]
    bar_span = 0
    if len(bar_ts) >= 2:
        positive_diffs = [
            current - previous
            for previous, current in itertools.pairwise(bar_ts)
            if current > previous
        ]
        if positive_diffs:
            bar_span = min(positive_diffs)
    for ev in events:
        tier = int(ev.get("tier") or 0)
        if tier not in (1, 2):
            continue
        raw_ts = ev.get("ts")
        at = int(raw_ts) if raw_ts is not None else _parse_ts(ev.get("event_at"))
        lead = TIER1_LEAD if tier == 1 else TIER2_LEAD
        start = at - lead
        end = at + COOLDOWN
        if tier == 1 and bar_ts and bar_span > 0:
            idx = bisect_right(bar_ts, end - bar_span) - 1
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
    if not isinstance(workspace, dict) or not isinstance(profile, dict):
        return 0.0
    params = workspace.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return 0.0
    requested = 0.25
    if "risk_pct" in params and params.get("risk_pct") is not None:
        raw_value = params.get("risk_pct")
        if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
            return 0.0
        try:
            raw = float(raw_value)
        except (TypeError, ValueError, OverflowError):
            return 0.0
        if not math.isfinite(raw) or raw <= 0:
            return 0.0
        requested = raw
    raw_cap = profile.get("max_risk_pct")
    if isinstance(raw_cap, bool) or not isinstance(raw_cap, (int, float)):
        return 0.0
    try:
        cap = float(raw_cap)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(cap) or cap <= 0:
        return 0.0
    return min(requested, cap)


def schedule_callbacks(
    profile: dict,
    *,
    ignore_weekend_holding: bool = False,
    ignore_overnight_holding: bool = False,
):
    if not isinstance(profile, dict):
        profile = {}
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

    return block_entry, force_exit


def profile_from_settings(settings: dict, *, profit_target_pct: float = 0.0) -> dict:
    if not isinstance(settings, dict):
        raise TypeError("settings must be an object")
    return {
        "profile": settings.get("profile", "custom"),
        "max_risk_pct": settings.get("max_risk_pct"),
        "daily_dd_pct": settings.get("daily_dd_pct"),
        "weekly_dd_pct": settings.get("weekly_dd_pct"),
        "kill_dd_pct": settings.get("kill_dd_pct"),
        "max_positions": settings.get("max_positions"),
        "max_consec_losses": settings.get("max_consec_losses"),
        "dd_mode": settings.get("dd_mode", "trailing"),
        "profit_target_pct": profit_target_pct,
        "no_weekend_holding": bool(settings.get("no_weekend_holding")),
        "no_overnight_holding": bool(settings.get("no_overnight_holding")),
        "gate_target_trades": settings.get("gate_target_trades"),
        "gate_min_expectancy_r": settings.get("gate_min_expectancy_r"),
        "gate_min_profit_factor": settings.get("gate_min_profit_factor"),
        "gate_max_drawdown_r": settings.get("gate_max_drawdown_r"),
        "gate_min_last50_r": settings.get("gate_min_last50_r"),
    }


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
    block_entry, force_exit = schedule_callbacks(
        profile,
        ignore_weekend_holding=ignore_weekend_holding,
        ignore_overnight_holding=ignore_overnight_holding,
    )
    replay_guardrails = dict(profile) if isinstance(profile, dict) else {}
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
