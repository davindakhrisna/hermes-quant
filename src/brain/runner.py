"""Strategy runner: turns closed recorded bars into risk-sized intents.

Execution is gated by account_guardrails.allow_live in the control plane;
the runner refuses to act while a position is open or the account is halted.
"""

from __future__ import annotations

import math
import os
import threading
import time
import urllib.error
from datetime import UTC, datetime, timedelta, timezone

import core_client
import postmortem
import rsi
from engine import Bar, compute_managed_sl, session_contains
from indicators.common import atr_last
from macro.bias import MACRO_MIN_CONFIDENCE, macro_opposes
from strategies.spec import parse_strategy_spec
from strategy import make_strategy

INTERVAL_SECONDS = float(os.environ.get("RUNNER_INTERVAL", "30"))
RISK_PCT = 0.25
MAX_MIN_VOLUME_OVERSHOOT = 1.15
VALID_EXECUTION_MODES = ("auto", "assist", "full")
TIMEFRAME_SECONDS = {
    "M1": 60,
    "M5": 300,
    "M15": 900,
    "M30": 1800,
    "H1": 3600,
    "H4": 14400,
    "D1": 86400,
}
POLL_BY_TIMEFRAME = {"M1": 5.0, "M5": 10.0}
WIB = timezone(timedelta(hours=7))


def normalize_execution_mode(value: str | None) -> str:
    if value is None:
        return "blocked"
    mode = str(value).strip().lower()
    if mode == "copilot":
        return "assist"
    return mode if mode in VALID_EXECUTION_MODES else "blocked"


def enqueue_whatsapp_notification(
    kind: str, text: str, workspace_id: int | None = None, payload: dict | None = None
) -> bool:
    try:
        core_client.enqueue_notification(kind, text, workspace_id, payload)
        return True
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print(f"runner: whatsapp notification skipped ({exc})", flush=True)
        return False


def format_copilot_timestamp(epoch_utc: float) -> str:
    """Format an epoch instant in WIB (UTC+7) and UTC for phone clock cross-check."""
    dt_utc = datetime.fromtimestamp(int(epoch_utc), tz=UTC)
    dt_wib = dt_utc.astimezone(WIB)
    return (
        f"{dt_wib.strftime('%Y-%m-%d %H:%M:%S')} WIB "
        f"({dt_utc.strftime('%H:%M:%S')} UTC)"
    )


def schedule_guard_flags(guardrails: dict | None) -> tuple[bool, bool, str]:
    """Return (block_entry, should_flatten, flatten_reason) from core /api/settings.

    Core computes the DST-aware America/New_York window (both Friday weekend and
    daily 16:45 ET pre-close / 15m before USTEC/XAUUSD 17:00 ET close) using
    embedded tzdata so Go and Python share a single source of truth.
    """
    if not isinstance(guardrails, dict):
        return True, True, "guardrails_missing"
    if (
        "no_weekend_holding" not in guardrails
        or "no_overnight_holding" not in guardrails
    ):
        return True, True, "schedule_settings_missing"
    weekend_on = bool(guardrails.get("no_weekend_holding"))
    daily_on = bool(guardrails.get("no_overnight_holding"))
    if not weekend_on and not daily_on:
        return False, False, ""
    if "schedule_block_entry" in guardrails and "schedule_should_flatten" in guardrails:
        return (
            bool(guardrails.get("schedule_block_entry")),
            bool(guardrails.get("schedule_should_flatten")),
            str(guardrails.get("schedule_flatten_reason") or ""),
        )
    if weekend_on and (
        "weekend_block_entry" not in guardrails
        or "weekend_should_flatten" not in guardrails
    ):
        return True, True, "weekend_settings_missing"
    if daily_on and (
        "daily_block_entry" not in guardrails
        or "daily_should_flatten" not in guardrails
    ):
        return True, True, "daily_settings_missing"
    w_block = weekend_on and bool(guardrails.get("weekend_block_entry"))
    w_flat = weekend_on and bool(guardrails.get("weekend_should_flatten"))
    d_block = daily_on and bool(guardrails.get("daily_block_entry"))
    d_flat = daily_on and bool(guardrails.get("daily_should_flatten"))
    reason = ""
    if w_flat:
        reason = "weekend-flatten"
    elif d_flat:
        reason = "daily-preclose-flatten"
    return (w_block or d_block), (w_flat or d_flat), reason


def weekend_guard_flags(guardrails: dict | None) -> tuple[bool, bool]:
    """Backward-compatible wrapper returning (block_entry, should_flatten)."""
    block_entry, should_flatten, _ = schedule_guard_flags(guardrails)
    return block_entry, should_flatten


def to_bars(rows: list[dict]) -> list[Bar]:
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


def signal_for(rows: list[dict], strategy) -> int:
    if len(rows) < 50:
        return 0
    return strategy.signal(to_bars(rows))


def in_utc_session(ts: int, start_hhmm: str, end_hhmm: str) -> bool:
    try:
        return session_contains(ts, start_hhmm, end_hhmm)
    except (TypeError, ValueError, OverflowError):
        return False


def poll_seconds(workspace: dict) -> float:
    """How often to look for a new bar. Scalping needs a fast loop."""
    params = workspace.get("params") or {}
    try:
        requested = float(params.get("poll_seconds", 0))
    except (TypeError, ValueError):
        requested = 0
    if requested >= 1:
        return min(requested, 60.0)
    return POLL_BY_TIMEFRAME.get(workspace.get("timeframe", ""), INTERVAL_SECONDS)


def bars_fresh(last_ts: int, now_ts: int, timeframe: str, grace: float = 2.0) -> bool:
    """A dead feed must never look like a tradable bar.

    MT5 closed bars carry their open timestamp, so a closed bar of span S stays
    the latest closed bar until now_ts reaches last_ts + 2*S.
    """
    span = TIMEFRAME_SECONDS.get(timeframe, 900)
    age = now_ts - last_ts
    if age < -120:
        return False
    return age <= span * grace + 120


def _positive_finite(*values: float) -> bool:
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        try:
            number = float(value)
        except (OverflowError, ValueError):
            return False
        if not math.isfinite(number):
            return False
    return True


def position_size(
    equity: float,
    risk_pct: float,
    stop_distance: float,
    tick_size: float,
    tick_value: float,
    volume_step: float,
    volume_min: float,
    volume_max: float = 0.0,
) -> float:
    """Lots that risk exactly risk_pct of equity at the given stop distance."""
    values = (
        equity,
        risk_pct,
        stop_distance,
        tick_size,
        tick_value,
        volume_step,
        volume_min,
    )
    if not _positive_finite(*values):
        return 0.0
    if not _positive_finite(volume_max) and volume_max != 0:
        return 0.0
    if isinstance(volume_max, bool) or not math.isfinite(volume_max) or volume_max < 0:
        return 0.0
    if min(values) <= 0:
        return 0.0
    if stop_distance < tick_size:
        return 0.0
    risk_money = equity * risk_pct / 100.0
    risk_per_lot = stop_distance / tick_size * tick_value
    if (
        not math.isfinite(risk_money)
        or not math.isfinite(risk_per_lot)
        or risk_per_lot <= 0
    ):
        return 0.0
    raw = risk_money / risk_per_lot
    if not math.isfinite(raw) or raw <= 0:
        return 0.0
    stepped = math.floor(raw / volume_step) * volume_step
    volume = max(stepped, volume_min)
    if volume_max > 0:
        volume = min(volume, volume_max)
    if not math.isfinite(volume) or volume <= 0:
        return 0.0
    return round(volume, 8)


def should_act(
    state: dict, last_bar_ts: int, last_acted_ts: int | None, signal: int
) -> bool:
    if state.get("halted"):
        return False
    if not state.get("live_workspace_id"):
        return False
    if state.get("open_positions", 0) > 0:
        return False
    if signal == 0:
        return False
    return last_acted_ts != last_bar_ts


def effective_risk_pct(workspace: dict, guardrails: dict | None = None) -> float:
    """Resolve per-trade risk_pct bounded by account_guardrails.max_risk_pct."""
    if not isinstance(workspace, dict) or not isinstance(guardrails, dict):
        return 0.0
    params = workspace.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return 0.0
    requested = RISK_PCT
    if "risk_pct" in params and params.get("risk_pct") is not None:
        try:
            raw = params["risk_pct"]
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                return 0.0
            raw_value = float(raw)
        except (TypeError, ValueError, OverflowError):
            return 0.0
        if not math.isfinite(raw_value) or raw_value <= 0:
            return 0.0
        requested = raw_value
    raw_cap = guardrails.get("max_risk_pct")
    try:
        if isinstance(raw_cap, bool) or not isinstance(raw_cap, (int, float)):
            return 0.0
        cap = float(raw_cap)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(cap) or cap <= 0:
        return 0.0
    return min(requested, cap)


def build_intent(
    workspace: dict,
    current: dict,
    symbol: dict,
    tick: dict | None,
    strategy,
    stop_distance: float,
    last_ts: int,
    signal: int,
    fallback_close: float,
    risk_pct: float,
    max_risk_pct: float | None = None,
) -> dict | None:
    """Build an order intent using live broker tick and configured reward_ratio."""
    if not isinstance(workspace, dict) or not isinstance(current, dict):
        return None
    if not isinstance(symbol, dict):
        return None
    if signal not in (1, -1):
        return None
    try:
        equity = float(current["equity"])
        stop = float(stop_distance)
        risk = float(risk_pct)
        tick_size = float(symbol["tick_size"])
        tick_value = float(symbol["tick_value"])
        volume_step = float(symbol["volume_step"])
        volume_min = float(symbol["volume_min"])
        volume_max_raw = symbol.get("volume_max", 0.0)
        volume_max = float(0.0 if volume_max_raw is None else volume_max_raw)
        digits = int(symbol["digits"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not _positive_finite(
        equity,
        stop,
        risk,
        tick_size,
        tick_value,
        volume_step,
        volume_min,
    ):
        return None
    if (
        not math.isfinite(volume_max)
        or volume_max < 0
        or digits < 0
        or stop < tick_size
    ):
        return None
    budget = risk if max_risk_pct is None else float(max_risk_pct)
    if not math.isfinite(budget) or budget <= 0 or risk > budget:
        return None
    side = "buy" if signal > 0 else "sell"
    direction = 1 if side == "buy" else -1
    try:
        if tick is not None:
            entry = float(tick["ask"]) if side == "buy" else float(tick["bid"])
        else:
            entry = float(fallback_close)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(entry) or entry <= 0:
        return None
    try:
        rr = float(
            getattr(strategy, "reward_ratio", 0.0) or workspace.get("target_rr", 2.0)
        )
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(rr) or rr <= 0:
        rr = 2.0
    sl = round(entry - direction * stop, digits)
    tp = round(entry + direction * rr * stop, digits)
    if (
        not math.isfinite(sl)
        or not math.isfinite(tp)
        or sl <= 0
        or tp <= 0
        or sl == entry
        or tp == entry
    ):
        return None
    if side == "buy" and (sl >= entry or tp <= entry):
        return None
    if side == "sell" and (sl <= entry or tp >= entry):
        return None
    submitted_stop = abs(entry - sl)
    volume = position_size(
        equity,
        risk,
        submitted_stop,
        tick_size,
        tick_value,
        volume_step,
        volume_min,
        volume_max,
    )
    if volume <= 0 or not math.isfinite(volume):
        return None
    effective_risk = submitted_stop / tick_size * tick_value * volume / equity * 100.0
    if (
        not math.isfinite(effective_risk)
        or effective_risk > budget * MAX_MIN_VOLUME_OVERSHOOT
    ):
        return None
    return {
        "workspace_id": current["live_workspace_id"],
        "idem_key": f"runner-{last_ts}-{side}",
        "symbol": workspace["symbol"],
        "side": side,
        "volume": volume,
        "risk_pct": risk,
        "sl": sl,
        "tp": tp,
    }


def apply_macro_bias_filter(
    signal: int,
    macro_snapshot: dict | None,
    mode: str = "none",
    threshold: float = 0.45,
    min_confidence: float = MACRO_MIN_CONFIDENCE,
) -> tuple[int, str]:
    """Gate opposing entries when fresh, high-confidence macro bias contradicts signal.

    Fail-safe: if macro_snapshot is missing, stale, or low-confidence, returns
    the original signal unchanged so an upstream outage never paralyzes trading.
    """
    if signal == 0 or mode != "filter_opposing" or not macro_snapshot:
        return signal, ""
    if not macro_opposes(
        signal,
        macro_snapshot,
        threshold,
        min_confidence=min_confidence,
        stale_blocks=False,
    ):
        return signal, ""
    bias = macro_snapshot.get("directional_bias", 0.0)
    conf = macro_snapshot.get("confidence", 0.0)
    side = "long" if signal == 1 else "short"
    return (
        0,
        f"macro_filter_blocked_{side}(bias={float(bias):+.2f}, conf={float(conf):.2f})",
    )


def _opened_seconds(pos: dict, now_epoch: int) -> int | None:
    raw = pos.get("opened_at")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    try:
        if isinstance(raw, bool):
            return None
        if isinstance(raw, (int, float)):
            opened = float(raw)
        elif isinstance(raw, str) and raw.strip().lstrip("+-").isdigit():
            opened = float(int(raw.strip()))
        else:
            text = str(raw).strip()
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            parsed = datetime.fromisoformat(text)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            opened = parsed.timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    if not math.isfinite(opened) or opened <= 0:
        return None
    if opened > now_epoch:
        return 0
    return max(0, int(now_epoch - opened))


def manage_open_positions(
    client,
    workspace: dict,
    strategy,
    bars: list[Bar],
    initial_stops: dict[str, float],
    signal: int = 0,
    now_ts: int | None = None,
) -> int:
    """Apply BE/ATR trailing stops plus exit_on_reverse and max_hold_bars parity."""
    try:
        be_trigger_r = float(getattr(strategy, "be_trigger_r", 0.0) or 0.0)
        trail_atr = float(getattr(strategy, "trail_atr", 0.0) or 0.0)
        atr_period_raw = getattr(strategy, "atr_period", 14)
        atr_period = int(14 if atr_period_raw is None else atr_period_raw)
        max_hold_bars = int(getattr(strategy, "max_hold_bars", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    if (
        not math.isfinite(be_trigger_r)
        or be_trigger_r < 0
        or not math.isfinite(trail_atr)
        or trail_atr < 0
        or atr_period < 1
        or max_hold_bars < 0
    ):
        return 0
    exit_on_reverse = bool(getattr(strategy, "exit_on_reverse", True))
    if (
        be_trigger_r <= 0
        and trail_atr <= 0
        and not (exit_on_reverse and signal != 0)
        and max_hold_bars <= 0
    ):
        return 0
    positions = client.positions()
    if not positions:
        return 0
    span = max(1, TIMEFRAME_SECONDS.get(str(workspace.get("timeframe", "M15")), 900))
    now_epoch = int(now_ts if now_ts is not None else time.time())
    try:
        ref_close = float(bars[-1].close) if bars else 0.0
    except (TypeError, ValueError, OverflowError):
        ref_close = 0.0
    if not math.isfinite(ref_close):
        ref_close = 0.0
    curr_atr = atr_last(bars, atr_period) if trail_atr > 0 and ref_close > 0 else 0.0
    if not math.isfinite(curr_atr) or curr_atr < 0:
        curr_atr = 0.0
    symbol_info: dict | None = None
    digits = 0
    tick_size = 0.0
    updated = 0
    for pos in positions:
        if not isinstance(pos, dict):
            continue
        if pos.get("symbol") != workspace.get("symbol"):
            continue
        ticket = str(pos.get("ticket", ""))
        if not ticket:
            continue
        try:
            side = 1 if int(pos.get("type", 0)) == 0 else -1

            # 1. Parity with engine.py: deterministic exit_on_reverse or max_hold_bars.
            # Enforce a 35s minimum hold on reverse exits to stay compliant with
            # prop-firm Quick Strike rules (<30s closes capped at 30% of profit).
            held_seconds = _opened_seconds(pos, now_epoch)
            should_close = False
            if (
                exit_on_reverse
                and signal == -side
                and held_seconds is not None
                and held_seconds >= 35
            ):
                should_close = True
            if max_hold_bars > 0 and (
                held_seconds is None or held_seconds // span >= max_hold_bars
            ):
                should_close = True
            if should_close and hasattr(client, "close_position"):
                client.close_position(ticket)
                initial_stops.pop(ticket, None)
                updated += 1
                continue

            # 2. BE & ATR trailing stop management (lazy symbol lookup).
            if be_trigger_r <= 0 and trail_atr <= 0:
                continue
            if ref_close <= 0:
                continue
            raw_entry = pos.get("price_open", 0.0)
            raw_sl = pos.get("sl", 0.0)
            entry = float(0.0 if raw_entry is None else raw_entry)
            cur_sl = float(0.0 if raw_sl is None else raw_sl)
            if not (
                math.isfinite(entry)
                and math.isfinite(cur_sl)
                and entry > 0
                and cur_sl > 0
            ):
                continue
            raw_init = pos.get("initial_sl", 0.0)
            try:
                persisted_init = float(0.0 if raw_init is None else raw_init)
            except (TypeError, ValueError, OverflowError):
                persisted_init = 0.0
            if not math.isfinite(persisted_init) or persisted_init <= 0:
                persisted_init = 0.0
            init_stop = (
                persisted_init
                if persisted_init > 0
                else initial_stops.setdefault(ticket, cur_sl)
            )
            if not math.isfinite(init_stop) or init_stop <= 0:
                continue
            new_sl = compute_managed_sl(
                side=side,
                entry=entry,
                initial_stop=init_stop,
                current_sl=cur_sl,
                reference_price=ref_close,
                current_atr=curr_atr,
                be_trigger_r=be_trigger_r,
                trail_atr=trail_atr,
            )
            if new_sl is None or not math.isfinite(new_sl):
                continue
            if symbol_info is None:
                fetched = client.symbol(workspace["symbol"])
                if not isinstance(fetched, dict):
                    raise ValueError("symbol payload invalid")
                fetched_digits = int(fetched["digits"])
                fetched_tick = float(fetched["tick_size"])
                if (
                    fetched_digits < 0
                    or not math.isfinite(fetched_tick)
                    or fetched_tick <= 0
                ):
                    raise ValueError("symbol tick/digits invalid")
                symbol_info = fetched
                digits = fetched_digits
                tick_size = fetched_tick
            rounded = round(new_sl, digits)
            if not math.isfinite(rounded):
                continue
            if abs(rounded - cur_sl) >= tick_size:
                client.modify_position(ticket, sl=rounded)
                updated += 1
        except (
            OSError,
            ValueError,
            KeyError,
            RuntimeError,
            TypeError,
            ArithmeticError,
        ) as exc:
            print(f"runner: position {ticket} skipped ({exc})", flush=True)
            continue
    return updated


def _intent_http_error(exc: urllib.error.HTTPError) -> tuple[int, str, str]:
    detail, payload = core_client.http_error_info(exc)
    state = str(payload.get("state") or "") if isinstance(payload, dict) else ""
    reason = ""
    if isinstance(payload, dict):
        reason = str(payload.get("reason") or payload.get("error") or "")
    if not reason:
        reason = detail or str(getattr(exc, "reason", "") or "")
    return int(exc.code), state, reason


def _wait(stop_event: threading.Event | None, seconds: float) -> bool:
    if stop_event is not None:
        return stop_event.wait(seconds)
    time.sleep(seconds)
    return False


def main(
    stop_event: threading.Event | None = None,
    on_heartbeat=None,
) -> int:
    last_acted: int | None = None
    last_pre_alerted: int | None = None
    last_weekend_warned: str | None = None
    last_review = 0.0
    last_rsi = 0.0
    interval = INTERVAL_SECONDS
    initial_stops: dict[str, float] = {}

    while not (stop_event and stop_event.is_set()):
        if on_heartbeat is not None:
            on_heartbeat()
        try:
            if time.time() - last_review >= 300:
                last_review = time.time()
                try:
                    new_rows = postmortem.review(core_client)
                    if new_rows:
                        print(f"runner: postmortems recorded={new_rows}", flush=True)
                except (OSError, ValueError, KeyError, RuntimeError) as exc:
                    print(f"runner: postmortem skipped ({exc})", flush=True)
            if time.time() - last_rsi >= 300:
                last_rsi = time.time()
                try:
                    pending = rsi.evaluate_rsi_trigger(core_client)
                    packet_workspace = pending.get("workspace") or {}
                    pending_id = int(
                        pending.get("workspace_id")
                        or pending.get("live_workspace_id")
                        or packet_workspace.get("id")
                        or 0
                    )
                    if (
                        pending.get("pending")
                        and not pending.get("failed_replay_test_id")
                        and not packet_workspace.get("paused")
                        and pending_id > 0
                    ):
                        result = core_client.pause_live_workspace(
                            pending_id,
                            list(pending.get("trigger_reasons") or []),
                        )
                        print(
                            f"runner: rsi paused workspace {pending_id} "
                            f"({pending.get('slot_status', 'slot')}) "
                            f"(closed={result.get('closed')}, errors={result.get('errors')})",
                            flush=True,
                        )
                    elif pending.get("pending"):
                        if pending.get("failed_replay_test_id"):
                            print(
                                f"runner: rsi pending (historical replay test #{pending.get('failed_replay_test_id')} failed; awaiting optimizer)",
                                flush=True,
                            )
                        elif packet_workspace.get("paused"):
                            print(
                                "runner: rsi pending (live workspace already paused)",
                                flush=True,
                            )
                        else:
                            print(
                                f"runner: rsi pending (workspace={pending_id})",
                                flush=True,
                            )
                    elif pending.get("warning"):
                        print(
                            f"runner: rsi warning ({pending.get('warning_reasons')})",
                            flush=True,
                        )
                except (OSError, ValueError, KeyError, RuntimeError) as exc:
                    print(f"runner: rsi check skipped ({exc})", flush=True)
            current = core_client.state()
            workspace = core_client.workspace()
            if not isinstance(current, dict) or not isinstance(workspace, dict):
                print(
                    "runner: invalid state/workspace payload, skipping cycle",
                    flush=True,
                )
                if _wait(stop_event, INTERVAL_SECONDS):
                    break
                continue
            interval = poll_seconds(workspace)
            try:
                guardrails = core_client.settings()
            except (
                OSError,
                ValueError,
                KeyError,
                RuntimeError,
                TypeError,
                ArithmeticError,
            ) as exc:
                print(
                    f"runner: settings unavailable, skipping cycle ({exc})", flush=True
                )
                if _wait(stop_event, interval):
                    break
                continue
            if not isinstance(guardrails, dict):
                print("runner: invalid settings payload, skipping cycle", flush=True)
                if _wait(stop_event, interval):
                    break
                continue
            execution_mode = normalize_execution_mode(guardrails.get("execution_mode"))
            if execution_mode not in VALID_EXECUTION_MODES:
                print(
                    f"runner: blocked — invalid or missing execution_mode "
                    f"{guardrails.get('execution_mode')!r}",
                    flush=True,
                )
                if _wait(stop_event, interval):
                    break
                continue
            risk_cap_raw = guardrails.get("max_risk_pct")
            try:
                if isinstance(risk_cap_raw, bool) or not isinstance(
                    risk_cap_raw, (int, float)
                ):
                    raise TypeError("max_risk_pct must be numeric")
                risk_cap = float(risk_cap_raw)
            except (TypeError, ValueError, OverflowError):
                risk_cap = 0.0
            if not math.isfinite(risk_cap) or risk_cap <= 0:
                print("runner: blocked — max_risk_pct missing or invalid", flush=True)
                if _wait(stop_event, interval):
                    break
                continue
            schedule_block_entry, schedule_should_flatten, flatten_reason = (
                schedule_guard_flags(guardrails)
            )
            snapshot = core_client.bars(
                workspace["symbol"], workspace["timeframe"], 500
            )
            if not snapshot:
                if _wait(stop_event, interval):
                    break
                continue
            strategy = make_strategy(
                workspace.get("params"),
                workspace.get("strategy_family") or "donchian-breakout",
            )
            spec = parse_strategy_spec(
                workspace.get("params"),
                workspace.get("strategy_family") or "donchian-breakout",
            )
            max_daily = int(spec.max_trades_per_day or 0)
            daily_cap_reached = (
                max_daily > 0 and int(workspace.get("entries_today") or 0) >= max_daily
            )
            last_ts = int(snapshot[-1]["ts"])
            if not bars_fresh(last_ts, int(time.time()), workspace["timeframe"]):
                print(f"runner: stale bars last={last_ts}, skipping", flush=True)
                if _wait(stop_event, interval):
                    break
                continue
            if (
                execution_mode in ("assist", "full")
                and schedule_should_flatten
                and current.get("open_positions", 0) > 0
            ):
                today_utc = datetime.now(UTC).strftime("%Y-%m-%d")
                warn_key = f"{flatten_reason or 'schedule'}:{today_utc}"
                if last_weekend_warned != warn_key:
                    try:
                        wa = core_client.whatsapp_runtime()
                    except (OSError, ValueError, KeyError, RuntimeError):
                        wa = {"verified": False}
                    if wa.get("verified"):
                        is_daily = flatten_reason == "daily-preclose-flatten"
                        title = (
                            "[DAILY FLATTEN REMINDER]"
                            if is_daily
                            else "[WEEKEND FLATTEN REMINDER]"
                        )
                        detail = (
                            "Daily pre-close guardrail is active (15m before 17:00 ET USTEC/XAUUSD close / rollover).\n"
                            "Close open positions manually in MT5 before 17:00 ET."
                            if is_daily
                            else "Prop-firm no-weekend-holding guardrail is active.\n"
                            "Close open positions manually in MT5 before Friday 17:00 ET market close."
                        )
                        msg = (
                            f"{title} {workspace['symbol']}\n"
                            f"Time: {format_copilot_timestamp(time.time())}\n"
                            f"Open positions: {current.get('open_positions', 0)}\n"
                            f"{detail}"
                        )
                        enqueue_whatsapp_notification(
                            "flatten_reminder", msg, workspace.get("id")
                        )
                        last_weekend_warned = warn_key
                        print(
                            f"runner: [{execution_mode}] queued {flatten_reason or 'schedule'} reminder",
                            flush=True,
                        )

            raw_signal = signal_for(snapshot, strategy)
            if execution_mode != "assist" and current.get("open_positions", 0) > 0:
                try:
                    moved = manage_open_positions(
                        core_client,
                        workspace,
                        strategy,
                        to_bars(snapshot),
                        initial_stops,
                        signal=raw_signal,
                    )
                    if moved:
                        print(f"runner: managed {moved} open position(s)", flush=True)
                except (OSError, ValueError, KeyError, RuntimeError) as exc:
                    print(f"runner: manage positions skipped ({exc})", flush=True)
            else:
                initial_stops.clear()
            signal = raw_signal
            macro_note = ""
            if signal != 0 and spec.regime_filter.macro_bias_mode == "filter_opposing":
                try:
                    macro_snap = core_client.macro_bias(
                        str(workspace.get("instrument") or "BTCUSD")
                    )
                except (OSError, ValueError, KeyError, RuntimeError):
                    macro_snap = None
                signal, macro_note = apply_macro_bias_filter(
                    signal,
                    macro_snap,
                    mode=spec.regime_filter.macro_bias_mode,
                    threshold=spec.regime_filter.macro_bias_threshold,
                )
                if macro_note:
                    print(f"runner: {macro_note}", flush=True)
            tf_span = TIMEFRAME_SECONDS.get(
                str(workspace.get("timeframe", "")).upper(), 0
            )
            entry_ts = last_ts + tf_span if tf_span > 0 else last_ts
            session_open = in_utc_session(
                entry_ts,
                str(workspace.get("session_start_utc") or ""),
                str(workspace.get("session_end_utc") or ""),
            )
            if (
                not schedule_block_entry
                and not workspace.get("paused")
                and not daily_cap_reached
                and session_open
                and should_act(current, last_ts, last_acted, signal)
            ):
                symbol = core_client.symbol(workspace["symbol"])
                stop_distance = strategy.stop_distance(to_bars(snapshot))
                try:
                    tick = core_client.price(workspace["symbol"])
                except (OSError, ValueError, KeyError, RuntimeError):
                    tick = None
                risk_pct = effective_risk_pct(workspace, guardrails)
                intent = build_intent(
                    workspace,
                    current,
                    symbol,
                    tick,
                    strategy,
                    stop_distance,
                    last_ts,
                    signal,
                    float(snapshot[-1]["close"]),
                    risk_pct,
                    max_risk_pct=risk_cap,
                )
                if intent is not None:
                    if execution_mode in ("assist", "full"):
                        # Assist/Full: signal goes through the Hermes WhatsApp
                        # outbox. Both modes fail closed if the connection is
                        # not verified; Assist never sends an order.
                        try:
                            wa = core_client.whatsapp_runtime()
                        except (OSError, ValueError, KeyError, RuntimeError):
                            wa = {"verified": False}
                        if not wa.get("verified"):
                            print(
                                f"runner: [{execution_mode}] blocked — Hermes WhatsApp not verified",
                                flush=True,
                            )
                            if _wait(stop_event, interval):
                                break
                            continue
                        entry_px = (
                            float(tick["ask"])
                            if (tick and intent["side"] == "buy" and tick.get("ask"))
                            else float(tick["bid"])
                            if (tick and intent["side"] == "sell" and tick.get("bid"))
                            else float(snapshot[-1]["close"])
                        )
                        sig_payload = {
                            "workspace_id": int(workspace["id"]),
                            "bar_ts": last_ts,
                            "symbol": workspace["symbol"],
                            "timeframe": workspace["timeframe"],
                            "side": intent["side"],
                            "entry_price": round(
                                entry_px, int(symbol.get("digits", 2))
                            ),
                            "sl": intent["sl"],
                            "tp": intent["tp"],
                            "volume": intent["volume"],
                            "risk_pct": intent["risk_pct"],
                            "macro_note": macro_note,
                            "rationale": f"{workspace.get('strategy_family')} bar={last_ts}",
                        }
                        core_client.record_copilot_signal(sig_payload)
                        side_tag = sig_payload["side"].upper()
                        tf_span = TIMEFRAME_SECONDS.get(
                            str(sig_payload["timeframe"]).upper(), 0
                        )
                        close_epoch = last_ts + tf_span if tf_span > 0 else last_ts
                        signal_tag = (
                            "ASSIST SIGNAL" if execution_mode == "assist" else "SIGNAL"
                        )
                        msg = (
                            f"[{signal_tag}] {side_tag} {sig_payload['symbol']} "
                            f"({sig_payload['timeframe']})\n"
                            f"Signal Time: {format_copilot_timestamp(time.time())}\n"
                            f"Candle Close: {format_copilot_timestamp(close_epoch)}\n"
                            f"Volume: {sig_payload['volume']} lot (Risk {sig_payload['risk_pct']}%)\n"
                            f"Entry: {sig_payload['entry_price']}\n"
                            f"SL: {sig_payload['sl']} | TP: {sig_payload['tp']}\n"
                            f"Strategy: {workspace.get('strategy_family')}\n"
                            f"Mode: {execution_mode.upper()}"
                        )
                        if not enqueue_whatsapp_notification(
                            "signal", msg, workspace.get("id"), sig_payload
                        ):
                            print(
                                f"runner: [{execution_mode}] signal queue failed; deferring action",
                                flush=True,
                            )
                            if _wait(stop_event, interval):
                                break
                            continue
                        print(
                            f"runner: [{execution_mode}] {sig_payload['side']} {sig_payload['symbol']} vol={sig_payload['volume']} bar={last_ts}",
                            flush=True,
                        )
                    if execution_mode == "assist":
                        last_acted = last_ts
                    else:
                        try:
                            result = core_client.place(intent)
                            if not isinstance(result, dict):
                                print(
                                    f"runner: malformed intent response bar={last_ts}, not treating as filled",
                                    flush=True,
                                )
                                last_acted = last_ts
                            else:
                                state = str(result.get("state") or "")
                                reason = str(result.get("reason") or "")
                                if state == "filled":
                                    print(
                                        f"runner: {intent['side']} vol={intent['volume']} bar={last_ts} -> filled",
                                        flush=True,
                                    )
                                    last_acted = last_ts
                                elif state == "rejected":
                                    print(
                                        f"runner: intent rejected bar={last_ts} reason={reason or 'unspecified'}, skipping retries",
                                        flush=True,
                                    )
                                    last_acted = last_ts
                                elif state == "unknown":
                                    print(
                                        f"runner: intent unknown/ambiguous bar={last_ts} reason={reason or 'unspecified'}; reconciliation required, skipping same-bar retry",
                                        flush=True,
                                    )
                                    enqueue_whatsapp_notification(
                                        "intent_unknown",
                                        f"[ORDER AMBIGUOUS] {intent['side'].upper()} {workspace['symbol']} {intent['volume']} lot (bar={last_ts})\n"
                                        f"Reason: {reason or 'broker confirmation timed out'}\n"
                                        "Auto-reconciliation will adopt a late fill; otherwise verify in MT5 and resolve in the dashboard.",
                                        workspace.get("id"),
                                        {
                                            "bar_ts": last_ts,
                                            "reason": reason,
                                            "side": intent["side"],
                                            "volume": intent["volume"],
                                        },
                                    )
                                    last_acted = last_ts
                                else:
                                    print(
                                        f"runner: intent state={state or 'missing'} bar={last_ts} reason={reason or 'unspecified'}; not treating as filled",
                                        flush=True,
                                    )
                                    last_acted = last_ts
                        except urllib.error.HTTPError as exc:
                            code, state, reason = _intent_http_error(exc)
                            if code == 422 or state == "rejected":
                                print(
                                    f"runner: intent rejected (422) bar={last_ts} reason={reason or 'unspecified'}, skipping retries",
                                    flush=True,
                                )
                                last_acted = last_ts
                            elif state == "unknown" or (
                                code == 503 and "unknown" in reason.lower()
                            ):
                                print(
                                    f"runner: intent unknown/ambiguous ({code}) bar={last_ts} reason={reason or 'unspecified'}; reconciliation required, skipping same-bar retry",
                                    flush=True,
                                )
                                enqueue_whatsapp_notification(
                                    "intent_unknown",
                                    f"[ORDER AMBIGUOUS ({code})] {intent['side'].upper()} {workspace['symbol']} {intent['volume']} lot (bar={last_ts})\n"
                                    f"Reason: {reason or 'broker confirmation timed out'}\n"
                                    "Auto-reconciliation will adopt a late fill; otherwise verify in MT5 and resolve in the dashboard.",
                                    workspace.get("id"),
                                    {
                                        "bar_ts": last_ts,
                                        "code": code,
                                        "reason": reason,
                                        "side": intent["side"],
                                        "volume": intent["volume"],
                                    },
                                )
                                last_acted = last_ts
                            elif 400 <= code < 500:
                                print(
                                    f"runner: intent client error ({code}) bar={last_ts} reason={reason or 'unspecified'}, skipping retries",
                                    flush=True,
                                )
                                last_acted = last_ts
                            else:
                                print(
                                    f"runner: intent service error ({code}) bar={last_ts} reason={reason or 'unspecified'}; will retry same idempotency key",
                                    flush=True,
                                )
            elif (
                not schedule_block_entry
                and not workspace.get("paused")
                and not daily_cap_reached
                and execution_mode in ("assist", "full")
                and (
                    guardrails.get("allow_live")
                    if "allow_live" in guardrails
                    else current.get("allow_live")
                )
                and not current.get("halted")
                and current.get("open_positions", 0) == 0
            ):
                # Stage 1 Pre-Close Lead Warning (M5+): alert user before the
                # forming candle closes so MT5 is already open & lot-sized.
                tf = str(workspace.get("timeframe", "")).upper()
                span = TIMEFRAME_SECONDS.get(tf, 0)
                if span >= 300:
                    try:
                        wa = core_client.whatsapp_runtime()
                    except (OSError, ValueError, KeyError, RuntimeError):
                        wa = {"verified": False}
                    lead_sec = int(wa.get("lead_seconds") or 0)
                    forming_open_ts = last_ts + span
                    sec_left = (last_ts + 2 * span) - int(time.time())
                    pre_session_open = in_utc_session(
                        forming_open_ts,
                        str(workspace.get("session_start_utc") or ""),
                        str(workspace.get("session_end_utc") or ""),
                    )
                    if (
                        pre_session_open
                        and wa.get("verified")
                        and lead_sec > 0
                        and 10 <= sec_left <= min(lead_sec, span - 15)
                        and last_pre_alerted != forming_open_ts
                    ):
                        try:
                            forming_snap = core_client.bars(
                                workspace["symbol"],
                                workspace["timeframe"],
                                500,
                                include_forming=True,
                            )
                            if forming_snap and int(forming_snap[-1]["ts"]) > last_ts:
                                pre_sig = signal_for(forming_snap, strategy)
                                if (
                                    pre_sig != 0
                                    and spec.regime_filter.macro_bias_mode
                                    == "filter_opposing"
                                ):
                                    try:
                                        macro_snap = core_client.macro_bias(
                                            str(workspace.get("instrument") or "BTCUSD")
                                        )
                                    except (
                                        OSError,
                                        ValueError,
                                        KeyError,
                                        RuntimeError,
                                    ):
                                        macro_snap = None
                                    pre_sig, _ = apply_macro_bias_filter(
                                        pre_sig,
                                        macro_snap,
                                        mode=spec.regime_filter.macro_bias_mode,
                                        threshold=spec.regime_filter.macro_bias_threshold,
                                    )
                                if pre_sig != 0:
                                    symbol = core_client.symbol(workspace["symbol"])
                                    stop_dist = strategy.stop_distance(
                                        to_bars(forming_snap)
                                    )
                                    try:
                                        tick = core_client.price(workspace["symbol"])
                                    except (
                                        OSError,
                                        ValueError,
                                        KeyError,
                                        RuntimeError,
                                    ):
                                        tick = None
                                    est = build_intent(
                                        workspace,
                                        current,
                                        symbol,
                                        tick,
                                        strategy,
                                        stop_dist,
                                        forming_open_ts,
                                        pre_sig,
                                        float(forming_snap[-1]["close"]),
                                        effective_risk_pct(workspace, guardrails),
                                        max_risk_pct=risk_cap,
                                    )
                                    if est is not None:
                                        est_side = est["side"].upper()
                                        mins = sec_left // 60
                                        rem = sec_left % 60
                                        eta = (
                                            f"{mins}m {rem}s" if mins > 0 else f"{rem}s"
                                        )
                                        pre_msg = (
                                            f"[PRE-ALERT ~{eta} to close] "
                                            f"Possible {est_side} {workspace['symbol']} ({tf})\n"
                                            f"Sent: {format_copilot_timestamp(time.time())}\n"
                                            f"Candle Close: {format_copilot_timestamp(last_ts + 2 * span)}\n"
                                            f"Prep Volume: {est['volume']} lot (Risk {est['risk_pct']}%)\n"
                                            f"Est. SL: {est['sl']} | Est. TP: {est['tp']}\n"
                                            f"Wait for [CONFIRMED ENTRY] at candle close."
                                        )
                                        enqueue_whatsapp_notification(
                                            "pre_alert", pre_msg, workspace.get("id")
                                        )
                                        last_pre_alerted = forming_open_ts
                                        print(
                                            f"runner: [{execution_mode}] pre-alert queued {est_side} {workspace['symbol']} eta={eta}",
                                            flush=True,
                                        )
                        except (OSError, ValueError, KeyError, RuntimeError) as exc:
                            print(
                                f"runner: [{execution_mode}] pre-alert skipped ({exc})",
                                flush=True,
                            )
        except (
            OSError,
            ValueError,
            KeyError,
            RuntimeError,
            TypeError,
            ArithmeticError,
        ) as exc:
            print(f"runner: {exc}", flush=True)
        if _wait(stop_event, interval):
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
