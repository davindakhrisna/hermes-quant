"""Deterministic bar-close backtest engine.

Rules that keep it honest:
- a signal is decided at the close of bar i and filled at the open of bar i+1;
- spread is paid on entry and exit, commission per lot on entry and exit;
- when a bar touches both stop and target, the stop wins (pessimistic);
- no future bar is ever read to decide a signal.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from indicators.common import atr_last
from macro.bias import MACRO_MIN_CONFIDENCE, macro_opposes

VALID_TIMEFRAMES = ("M1", "M5", "M15", "M30", "H1", "H4", "D1")


def normalize_timeframe(value, default: str = "M15") -> str:
    text = str(value).strip().upper() if value is not None else ""
    timeframe = text or default
    if timeframe not in VALID_TIMEFRAMES:
        raise ValueError(f"unsupported timeframe {value!r}")
    return timeframe


def _finite_number(
    value,
    label: str,
    *,
    positive: bool = False,
    nonnegative: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"engine: {label} must be a number")
    try:
        number = float(value)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"engine: {label} must be finite") from exc
    if not math.isfinite(number):
        raise ValueError(f"engine: {label} must be finite")
    if positive and number <= 0:
        raise ValueError(f"engine: {label} must be positive")
    if nonnegative and number < 0:
        raise ValueError(f"engine: {label} must be >= 0")
    return number


def _finite_int(value, label: str, *, minimum: int | None = None) -> int:
    number = _finite_number(value, label)
    if number != math.trunc(number):
        raise ValueError(f"engine: {label} must be an integer")
    result = int(number)
    if minimum is not None and result < minimum:
        raise ValueError(f"engine: {label} must be >= {minimum}")
    return result


@dataclass(frozen=True)
class Bar:
    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: int = 0


@dataclass(frozen=True)
class Costs:
    spread: float = (
        0.0  # full bid-ask spread in price units (half on entry, half on exit)
    )
    commission: float = (
        0.0  # account currency per lot per side (or price units if tick_size==0)
    )
    lot: float = 1.0
    swap: float = 0.0  # account currency per lot (negative = cost)
    tick_size: float = 0.0  # optional runtime symbol_info tick_size
    tick_value: float = 0.0  # optional runtime symbol_info tick_value


@dataclass
class Trade:
    entry_ts: int
    exit_ts: int
    side: int  # 1 long, -1 short
    entry: float
    exit: float
    stop: float
    target: float
    r_multiple: float
    costs: float
    gross_r_multiple: float = 0.0


@dataclass(frozen=True)
class OpenTrade:
    entry_ts: int
    side: int
    entry: float
    initial_stop: float
    stop: float
    target: float


@dataclass
class Result:
    trades: list[Trade] = field(default_factory=list)
    equity: list[float] = field(default_factory=list)
    failure_reason: str = ""
    target_reached: bool = False
    open_trade: OpenTrade | None = None

    @property
    def wins(self) -> int:
        return sum(1 for t in self.trades if t.r_multiple > 0)

    @property
    def win_rate(self) -> float:
        return 100.0 * self.wins / len(self.trades) if self.trades else 0.0

    @property
    def expectancy_r(self) -> float:
        return (
            sum(t.r_multiple for t in self.trades) / len(self.trades)
            if self.trades
            else 0.0
        )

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

    @property
    def max_drawdown_r(self) -> float:
        cum = 0.0
        peak = 0.0
        worst = 0.0
        for trade in self.trades:
            cum += trade.r_multiple
            peak = max(peak, cum)
            worst = max(worst, peak - cum)
        return worst


def compute_managed_sl(
    side: int,
    entry: float,
    initial_stop: float,
    current_sl: float,
    reference_price: float,
    current_atr: float,
    be_trigger_r: float = 0.0,
    trail_atr: float = 0.0,
) -> float | None:
    """Return a strictly tighter stop-loss level, or None if no move is warranted.

    Shared by both engine.py (causal bar-close check) and runner.py (live position
    management via POST /api/positions/{ticket}/modify) for exact parity.
    """
    initial_risk = abs(entry - initial_stop)
    if initial_risk <= 0 or reference_price <= 0:
        return None
    best = current_sl
    moved = False

    if be_trigger_r > 0:
        excursion = (reference_price - entry) * side
        if excursion >= be_trigger_r * initial_risk and (
            (side == 1 and entry > best) or (side == -1 and entry < best)
        ):
            best = entry
            moved = True

    if trail_atr > 0 and current_atr > 0:
        trail_dist = current_atr * trail_atr
        candidate = reference_price - side * trail_dist
        if (side == 1 and best < candidate < reference_price) or (
            side == -1 and reference_price < candidate < best
        ):
            best = candidate
            moved = True

    return best if moved else None


class _BarsView(Sequence):
    __slots__ = ("_bars", "_length", "_offset")

    def __init__(
        self, bars: Sequence[Bar], offset: int = 0, length: int | None = None
    ) -> None:
        self._bars = bars
        self._offset = offset
        self._length = len(bars) - offset if length is None else length

    def __len__(self) -> int:
        return self._length

    def __getitem__(self, key):
        if isinstance(key, slice):
            start, stop, step = key.indices(self._length)
            if step == 1:
                return _BarsView(self._bars, self._offset + start, max(0, stop - start))
            return [self._bars[self._offset + i] for i in range(start, stop, step)]
        index = key + self._length if key < 0 else key
        if index < 0 or index >= self._length:
            raise IndexError(key)
        return self._bars[self._offset + index]

    def __iter__(self):
        end = self._offset + self._length
        for index in range(self._offset, end):
            yield self._bars[index]


def _signal_series(bars: Sequence[Bar], strategy) -> list[int]:
    """Signals are produced with only bars[0..i] visible."""
    compute = getattr(strategy, "signals", None)
    if callable(compute):
        out = list(compute(bars))
        if len(out) != len(bars):
            raise ValueError("engine: strategy.signals must align 1:1 with bars")
        return [int(signal) for signal in out]
    out: list[int] = [0] * len(bars)
    for i in range(len(bars)):
        out[i] = strategy.signal(_BarsView(bars, 0, i + 1))
    return out


def _in_utc_session(ts: int, start_hhmm: str, end_hhmm: str) -> bool:
    return session_contains(ts, start_hhmm, end_hhmm)


def _close_position(
    filled: dict,
    exit_price: float,
    exit_ts: int,
    costs: Costs,
    equity: float,
    risk_pct: float,
    result: Result,
) -> float:
    # Entry already paid half-spread; exit pays the other half (exact 1.0x total).
    exit_spread = costs.spread / 2.0
    gross_move = (exit_price - filled["entry"]) * filled["side"]
    net_move = gross_move - exit_spread
    # R is always normalized to INITIAL risk, not tightened BE/trailing stop!
    risk_price = abs(filled["entry"] - filled["initial_stop"])
    cost_r = 0.0
    if risk_price > 0:
        if costs.tick_size > 0 and costs.tick_value > 0:
            risk_per_lot = (risk_price / costs.tick_size) * costs.tick_value
            comm_swap_r = (
                (2.0 * costs.commission + abs(costs.swap)) / risk_per_lot
                if risk_per_lot > 0
                else 0.0
            )
        else:
            comm_swap_r = (2.0 * costs.commission + abs(costs.swap)) / risk_price
        r = (net_move / risk_price) - comm_swap_r
        cost_r = costs.spread / risk_price + comm_swap_r
    else:
        r = 0.0
    risk_dollars = equity * (risk_pct / 100.0)
    new_equity = max(0.0, equity + r * risk_dollars)
    if not math.isfinite(r) or not math.isfinite(new_equity):
        raise ValueError("engine: non-finite trade result")
    result.trades.append(
        Trade(
            entry_ts=filled["ts"],
            exit_ts=exit_ts,
            side=filled["side"],
            entry=filled["entry"],
            exit=exit_price,
            stop=filled["stop"],
            target=filled["target"],
            r_multiple=r,
            costs=costs.spread + 2.0 * costs.commission + abs(costs.swap),
            gross_r_multiple=r + cost_r,
        )
    )
    result.equity.append(new_equity)
    return new_equity


def _macro_allows_entry(
    want: int,
    snap: dict | None,
    mode: str,
    threshold: float,
) -> bool:
    if mode != "filter_opposing":
        return True
    return not macro_opposes(
        want,
        snap,
        threshold,
        min_confidence=MACRO_MIN_CONFIDENCE,
        stale_blocks=True,
    )


def _parse_session_hhmm(value: str, label: str) -> int | None:
    text = str(value or "").strip()
    if not text:
        return None
    parts = text.split(":")
    if len(parts) != 2:
        raise ValueError(f"engine: invalid {label} {value!r}")
    try:
        hours, minutes = int(parts[0]), int(parts[1])
    except ValueError as exc:
        raise ValueError(f"engine: invalid {label} {value!r}") from exc
    if not (0 <= hours < 24 and 0 <= minutes < 60):
        raise ValueError(f"engine: invalid {label} {value!r}")
    return hours * 60 + minutes


def _session_start_minutes(session_start_utc: str) -> int:
    result = _parse_session_hhmm(session_start_utc, "session_start_utc")
    return 0 if result is None else result


def session_contains(ts: int, start_hhmm: str, end_hhmm: str) -> bool:
    start_m = _parse_session_hhmm(start_hhmm, "session_start_utc")
    end_m = _parse_session_hhmm(end_hhmm, "session_end_utc")
    if start_m is None or end_m is None:
        return True
    if start_m == end_m:
        return True
    minute_of_day = (int(ts) % 86400) // 60
    if end_m > start_m:
        return start_m <= minute_of_day < end_m
    return minute_of_day >= start_m or minute_of_day < end_m


def _trading_day(ts: int, session_start_minutes: int = 0) -> int:
    shifted = int(ts) - session_start_minutes * 60
    return int(shifted) // 86400


def _week_key(ts: int, session_start_minutes: int = 0) -> tuple[int, int]:
    d = datetime.fromtimestamp(
        _trading_day(ts, session_start_minutes) * 86400, tz=UTC
    ).date()
    iso = d.isocalendar()
    return (iso.year, iso.week)


def run(
    bars: Sequence[Bar],
    strategy,
    costs: Costs,
    initial_equity: float = 10_000.0,
    risk_pct: float = 0.5,
    session_start_utc: str = "",
    session_end_utc: str = "",
    macro_bias_series: Sequence[dict | None] | None = None,
    macro_bias_mode: str = "off",
    macro_bias_threshold: float = 0.25,
    trade_start_ts: int | None = None,
    window_end_ts: int | None = None,
    max_trades: int = 0,
    max_trades_per_day: int = 0,
    guardrails: dict | None = None,
    news_windows: Sequence[tuple[int, int]] = (),
    block_entry_fn: Callable[[int], bool] | None = None,
    force_exit_fn: Callable[[int], bool] | None = None,
) -> Result:
    if len(bars) < 3:
        raise ValueError("engine: need at least 3 bars")
    for index, bar in enumerate(bars):
        for field_name in ("open", "high", "low", "close"):
            value = _finite_number(
                getattr(bar, field_name), f"bar[{index}].{field_name}", positive=True
            )
            if field_name == "high" and value < float(bar.low):
                raise ValueError(f"engine: bar[{index}] high < low")
        _finite_number(
            getattr(bar, "volume", 0), f"bar[{index}].volume", nonnegative=True
        )
        _finite_number(getattr(bar, "ts", None), f"bar[{index}].ts")
    initial_equity = _finite_number(initial_equity, "initial_equity", positive=True)
    risk_pct = _finite_number(risk_pct, "risk_pct", positive=True)
    if not math.isfinite(initial_equity * risk_pct / 100.0):
        raise ValueError("engine: risk budget overflow")
    for cost_field in (
        "spread",
        "commission",
        "lot",
        "swap",
        "tick_size",
        "tick_value",
    ):
        cost_value = _finite_number(
            getattr(costs, cost_field, 0.0), f"costs.{cost_field}"
        )
        if (
            cost_field in ("spread", "commission", "tick_size", "tick_value")
            and cost_value < 0
        ):
            raise ValueError(f"engine: costs.{cost_field} must be >= 0")
        if cost_field == "lot" and cost_value <= 0:
            raise ValueError("engine: costs.lot must be positive")
    if isinstance(max_trades_per_day, bool) or not isinstance(max_trades_per_day, int):
        raise TypeError("engine: max_trades_per_day must be a non-negative integer")
    if max_trades_per_day < 0:
        raise ValueError("engine: max_trades_per_day must be >= 0")
    if isinstance(max_trades, bool) or not isinstance(max_trades, int):
        raise TypeError("engine: max_trades must be a non-negative integer")
    if max_trades < 0:
        raise ValueError("engine: max_trades must be >= 0")
    macro_bias_mode = str(macro_bias_mode or "off")
    if macro_bias_mode not in ("off", "none", "filter_opposing"):
        raise ValueError(f"engine: invalid macro_bias_mode {macro_bias_mode!r}")
    if macro_bias_mode == "filter_opposing":
        if macro_bias_series is None or len(macro_bias_series) < len(bars):
            raise ValueError(
                "engine: complete macro_bias_series required for filter_opposing"
            )
        if not any(item is not None for item in macro_bias_series):
            raise ValueError("engine: macro_bias_series is empty for filter_opposing")
    macro_bias_threshold = _finite_number(
        macro_bias_threshold, "macro_bias_threshold", nonnegative=True
    )
    reward_ratio = _finite_number(
        getattr(strategy, "reward_ratio", None), "strategy.reward_ratio", positive=True
    )
    be_trigger_r = _finite_number(
        getattr(strategy, "be_trigger_r", 0.0),
        "strategy.be_trigger_r",
        nonnegative=True,
    )
    trail_atr = _finite_number(
        getattr(strategy, "trail_atr", 0.0), "strategy.trail_atr", nonnegative=True
    )
    max_hold_bars = _finite_int(
        getattr(strategy, "max_hold_bars", 0), "strategy.max_hold_bars", minimum=0
    )
    atr_period = _finite_int(
        getattr(strategy, "atr_period", 14), "strategy.atr_period", minimum=1
    )
    signals = _signal_series(bars, strategy)
    result = Result()
    equity = initial_equity
    result.equity.append(equity)

    exit_on_reverse = bool(getattr(strategy, "exit_on_reverse", True))
    guard = guardrails if guardrails is not None else {}
    if not isinstance(guard, dict):
        raise TypeError("engine: guardrails must be an object")
    daily_dd = _finite_number(
        guard.get("daily_dd_pct") or 0.0, "guardrails.daily_dd_pct", nonnegative=True
    )
    weekly_dd = _finite_number(
        guard.get("weekly_dd_pct") or 0.0, "guardrails.weekly_dd_pct", nonnegative=True
    )
    kill_dd = _finite_number(
        guard.get("kill_dd_pct") or 0.0, "guardrails.kill_dd_pct", nonnegative=True
    )
    dd_mode = str(guard.get("dd_mode") or "trailing")
    profit_target = _finite_number(
        guard.get("profit_target_pct") or 0.0,
        "guardrails.profit_target_pct",
        nonnegative=True,
    )
    max_consec = _finite_int(
        guard.get("max_consec_losses") or 0,
        "guardrails.max_consec_losses",
        minimum=0,
    )
    peak_eq = equity
    day_start_eq = equity
    week_start_eq = equity
    start_minutes = _session_start_minutes(session_start_utc)
    _parse_session_hhmm(session_end_utc, "session_end_utc")
    cur_day = _trading_day(bars[0].ts, start_minutes)
    cur_week = _week_key(bars[0].ts, start_minutes)
    trades_by_day: dict[int, int] = {}
    consec_losses = 0
    halted = False
    day_halted = False
    week_halted = False
    news_starts = [int(w[0]) for w in news_windows]
    news_ends = [int(w[1]) for w in news_windows]

    def in_news_blackout(ts: int) -> bool:
        if not news_starts:
            return False
        idx = bisect_right(news_starts, ts) - 1
        return idx >= 0 and ts <= news_ends[idx]

    def roll_calendar(ts: int, eq_before: float) -> None:
        nonlocal \
            cur_day, \
            cur_week, \
            day_start_eq, \
            week_start_eq, \
            day_halted, \
            week_halted, \
            consec_losses
        d = _trading_day(ts, start_minutes)
        w = _week_key(ts, start_minutes)
        if d != cur_day:
            cur_day = d
            day_start_eq = eq_before
            day_halted = False
            consec_losses = 0
        if w != cur_week:
            cur_week = w
            week_start_eq = eq_before
            week_halted = False

    def after_close(r: float, new_equity: float, ts: int, eq_before: float) -> None:
        nonlocal peak_eq, consec_losses, halted, day_halted, week_halted
        roll_calendar(ts, eq_before)
        peak_eq = max(peak_eq, new_equity)
        consec_losses = consec_losses + 1 if r <= 0 else 0
        if kill_dd > 0:
            if dd_mode == "static":
                dd_pct = (initial_equity - new_equity) / initial_equity * 100.0
            else:
                dd_pct = (
                    (peak_eq - new_equity) / peak_eq * 100.0 if peak_eq > 0 else 0.0
                )
            if dd_pct >= kill_dd:
                result.failure_reason = (
                    f"account_kill_dd_breach({dd_pct:.2f}%>={kill_dd:.2f}%)"
                )
                return
        if daily_dd > 0 and day_start_eq > 0:
            day_pct = (day_start_eq - new_equity) / day_start_eq * 100.0
            if day_pct >= daily_dd:
                day_halted = True
        if weekly_dd > 0 and week_start_eq > 0:
            week_pct = (week_start_eq - new_equity) / week_start_eq * 100.0
            if week_pct >= weekly_dd:
                week_halted = True
        if max_consec > 0 and consec_losses >= max_consec:
            day_halted = True
        if profit_target > 0 and initial_equity > 0:
            profit_pct = (new_equity - initial_equity) / initial_equity * 100.0
            if profit_pct >= profit_target:
                result.target_reached = True
                halted = True

    position: dict | None = None
    for i in range(len(bars) - 1):
        curr = bars[i]
        nxt = bars[i + 1]
        if window_end_ts is not None and nxt.ts > window_end_ts:
            break
        if max_trades > 0 and len(result.trades) >= max_trades:
            break
        want = signals[i]
        if trade_start_ts is not None and curr.ts <= trade_start_ts:
            want = 0
        roll_calendar(nxt.ts, equity)

        if position is not None:
            filled = position
            # Causal post-entry stop management evaluated on closed bar i before bar i+1 opens
            if (be_trigger_r > 0 or trail_atr > 0) and i >= filled["entry_idx"]:
                curr_atr = atr_last(bars[: i + 1], atr_period) if trail_atr > 0 else 0.0
                new_sl = compute_managed_sl(
                    side=filled["side"],
                    entry=filled["entry"],
                    initial_stop=filled["initial_stop"],
                    current_sl=filled["stop"],
                    reference_price=curr.close,
                    current_atr=curr_atr,
                    be_trigger_r=be_trigger_r,
                    trail_atr=trail_atr,
                )
                if new_sl is not None:
                    filled["stop"] = new_sl

            held_bars = (i + 1) - filled["entry_idx"]
            hit_max_hold = max_hold_bars > 0 and held_bars >= max_hold_bars
            hit_reverse = exit_on_reverse and want == -filled["side"]

            hit_force = force_exit_fn is not None and force_exit_fn(nxt.ts)
            # Deterministic bar-open exits execute at nxt.open BEFORE intrabar extremes.
            exit_price = None
            if hit_max_hold or hit_reverse or hit_force:
                exit_price = nxt.open
            else:
                hit_stop = (
                    (nxt.low <= filled["stop"])
                    if filled["side"] == 1
                    else (nxt.high >= filled["stop"])
                )
                hit_target = (
                    (nxt.high >= filled["target"])
                    if filled["side"] == 1
                    else (nxt.low <= filled["target"])
                )
                if hit_stop:
                    exit_price = filled["stop"]
                elif hit_target:
                    exit_price = filled["target"]

            if exit_price is not None:
                eq_before = equity
                equity = _close_position(
                    filled, exit_price, nxt.ts, costs, equity, risk_pct, result
                )
                after_close(result.trades[-1].r_multiple, equity, nxt.ts, eq_before)
                position = None
                if result.failure_reason:
                    break
                continue

        macro_snap = (
            macro_bias_series[i]
            if macro_bias_series is not None and i < len(macro_bias_series)
            else None
        )
        if (
            position is None
            and not halted
            and not day_halted
            and not week_halted
            and not result.target_reached
            and not result.failure_reason
            and want in (1, -1)
            and _in_utc_session(nxt.ts, session_start_utc, session_end_utc)
            and not in_news_blackout(nxt.ts)
            and not (block_entry_fn is not None and block_entry_fn(nxt.ts))
            and (
                max_trades_per_day <= 0
                or trades_by_day.get(_trading_day(nxt.ts, start_minutes), 0)
                < max_trades_per_day
            )
            and _macro_allows_entry(
                want, macro_snap, macro_bias_mode, macro_bias_threshold
            )
        ):
            stop_distance = strategy.stop_distance(bars[: i + 1])
            stop_distance = _finite_number(stop_distance, "strategy.stop_distance")
            if stop_distance > 0:
                entry_day = _trading_day(nxt.ts, start_minutes)
                trades_by_day[entry_day] = trades_by_day.get(entry_day, 0) + 1
                entry = nxt.open + costs.spread / 2.0 * want
                init_stop = entry - stop_distance * want
                filled = {
                    "side": want,
                    "ts": nxt.ts,
                    "entry_idx": i + 1,
                    "entry": entry,
                    "initial_stop": init_stop,
                    "stop": init_stop,
                    "target": entry + reward_ratio * stop_distance * want,
                }
                # Entry bar itself can hit SL or TP intrabar (conservative: SL first).
                hit_stop = (
                    (nxt.low <= filled["stop"])
                    if want == 1
                    else (nxt.high >= filled["stop"])
                )
                hit_target = (
                    (nxt.high >= filled["target"])
                    if want == 1
                    else (nxt.low <= filled["target"])
                )
                if hit_stop or hit_target:
                    exit_price = filled["stop"] if hit_stop else filled["target"]
                    eq_before = equity
                    equity = _close_position(
                        filled, exit_price, nxt.ts, costs, equity, risk_pct, result
                    )
                    after_close(result.trades[-1].r_multiple, equity, nxt.ts, eq_before)
                    if result.failure_reason:
                        break
                else:
                    position = filled
    if position is not None:
        result.open_trade = OpenTrade(
            entry_ts=int(position["ts"]),
            side=int(position["side"]),
            entry=float(position["entry"]),
            initial_stop=float(position["initial_stop"]),
            stop=float(position["stop"]),
            target=float(position["target"]),
        )
    return result
