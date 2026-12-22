"""Parallel replay gate + continuous paper-track worker.

Replay tests are the promotion gate: each workspace consumes the next 180-day
window from its per symbol/timeframe monotonic cursor, executes the full
simulated runner, and core recomputes the profile-owned gate from durable
trades. Paper tracks run continuously on live bars for every active workspace
(including the live symbol as shadow) and never gate promotion.
"""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import core_client
import simulation
from engine import Bar, Costs, run
from macro.bias import align_macro_to_bars
from strategies.spec import parse_strategy_spec
from strategy import make_strategy

INTERVAL_SECONDS = float(os.environ.get("FORWARD_TEST_INTERVAL", "30"))
BARS_LIMIT = 5000
WARMUP_BARS = 3000


def _parse_ts(raw) -> int:
    if isinstance(raw, (int, float)):
        return int(raw)
    value = str(raw or "").strip()
    if not value:
        raise ValueError("forward test start_bar_ts is required")
    if value.lstrip("-").isdigit():
        return int(value)
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp())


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


def _live_costs(client, symbol: str) -> Costs:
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


def simulate_forward(test: dict, client=None) -> dict:
    """Legacy single-window simulator retained for existing callers/tests."""
    core = client or core_client
    workspace = test.get("workspace") or {}
    symbol = str(workspace.get("symbol") or "")
    timeframe = str(workspace.get("timeframe") or "M15")
    family = str(workspace.get("strategy_family") or "donchian-breakout")
    if not symbol:
        raise ValueError("forward test workspace has no symbol")
    start_ts = _parse_ts(str(test.get("start_bar_ts") or ""))
    rows = core.bars(symbol, timeframe, BARS_LIMIT)
    bars = _to_bars(rows)
    post_creation = [b for b in bars if b.ts > start_ts]
    if len(post_creation) < 2:
        return {"trades": [], "last_bar_ts": 0}
    params = workspace.get("params") or {}
    strategy = make_strategy(params, family)
    costs = _live_costs(core, symbol)
    spec = parse_strategy_spec(params, family)
    macro_series = None
    if spec.regime_filter.macro_bias_mode == "filter_opposing":
        instrument = str(workspace.get("instrument") or "BTCUSD").upper()
        try:
            snaps = core.macro_history(instrument, limit=1000)
            if snaps:
                macro_series = align_macro_to_bars(bars, snaps)
        except (OSError, ValueError, KeyError, RuntimeError):
            macro_series = None
    result = run(
        bars,
        strategy,
        costs,
        initial_equity=10_000.0,
        risk_pct=0.5,
        session_start_utc=str(workspace.get("session_start_utc") or ""),
        session_end_utc=str(workspace.get("session_end_utc") or ""),
        macro_bias_series=macro_series,
        macro_bias_mode=spec.regime_filter.macro_bias_mode,
        macro_bias_threshold=spec.regime_filter.macro_bias_threshold,
        max_trades_per_day=spec.max_trades_per_day,
        trade_start_ts=start_ts,
    )
    trades = simulation.trade_payload(result, symbol, start_ts, "forward")
    return {"trades": trades, "last_bar_ts": int(post_creation[-1].ts)}


def _macro_series(core, workspace: dict, bars: list[Bar]) -> tuple[object, str]:
    spec = parse_strategy_spec(
        workspace.get("params") or {},
        str(workspace.get("strategy_family") or "donchian-breakout"),
    )
    if spec.regime_filter.macro_bias_mode != "filter_opposing":
        return None, ""
    instrument = str(workspace.get("instrument") or "BTCUSD").upper()
    snaps = core.macro_history(instrument, limit=1000)
    if not snaps:
        return None, "macro_history_missing_for_filter_opposing"
    series = align_macro_to_bars(bars, snaps)
    if not any(item is not None for item in series):
        return None, "macro_history_missing_for_filter_opposing"
    return series, ""


def _run_replay_test(test: dict, core) -> str | None:
    test_id = int(test.get("id") or 0)
    workspace = test.get("workspace") or {}
    profile = test.get("profile") or {}
    symbol = str(workspace.get("symbol") or "")
    timeframe = str(workspace.get("timeframe") or "M15")
    if test_id <= 0 or not symbol:
        return None
    start = _parse_ts(test.get("start_bar_ts"))
    end = _parse_ts(test.get("window_end_ts"))
    target = int(profile.get("gate_target_trades") or 200)
    if end > time.time() + 300:
        core.record_replay_result(
            test_id,
            [],
            start,
            True,
            "replay_window_ahead_of_clock",
        )
        print(
            f"forward: replay #{test_id} failed closed: window end is in the future",
            flush=True,
        )
        return None
    if not core.news_coverage(start, end):
        core.record_replay_result(
            test_id,
            [],
            start,
            True,
            "news_calendar_coverage_missing",
        )
        print(
            f"forward: replay #{test_id} failed closed: news coverage missing",
            flush=True,
        )
        return None
    rows = core.replay_bars(symbol, timeframe, start, end, warmup=WARMUP_BARS)
    bars = _to_bars(rows)
    events = core.news_events(max(0, start - 7200), end + 7200)
    news_windows = simulation.news_blackout_windows(events, bars)
    macro_series, macro_err = _macro_series(core, workspace, bars)
    if macro_err:
        core.record_replay_result(test_id, [], start, True, macro_err)
        print(f"forward: replay #{test_id} failed closed: {macro_err}", flush=True)
        return None
    costs = simulation.live_costs(core, symbol)
    result = simulation.simulate(
        workspace,
        profile,
        bars,
        costs,
        start_ts=start,
        window_end_ts=end,
        max_trades=target,
        news_windows=news_windows,
        macro_series=macro_series,
        initial_equity=10_000.0,
    )
    trades = simulation.trade_payload(result, symbol, start, "replay")
    range_bars = [b for b in bars if start < b.ts <= end]
    if len(trades) >= target or result.failure_reason or result.target_reached:
        last_bar = int(trades[-1]["closed_at"]) if trades else start
    else:
        last_bar = range_bars[-1].ts if range_bars else start
    complete = bool(
        len(trades) >= target
        or result.failure_reason
        or result.target_reached
        or time.time() >= end
    )
    error = result.failure_reason
    if not rows:
        error = "replay_bars_missing"
        complete = True
    payload = core.record_replay_result(test_id, trades, last_bar, complete, error)
    print(
        f"forward: replay #{test_id} status={payload.get('status')} "
        f"n={len(trades)} {('error=' + error) if error else ''}",
        flush=True,
    )
    return None


def _run_paper_track(track: dict, core) -> str | None:
    track_id = int(track.get("id") or 0)
    workspace = track.get("workspace") or {}
    profile = track.get("profile") or {}
    symbol = str(workspace.get("symbol") or "")
    timeframe = str(workspace.get("timeframe") or "M15")
    if track_id <= 0 or not symbol or workspace.get("paused"):
        return None
    start = _parse_ts(track.get("start_bar_ts"))
    rows = core.replay_bars(symbol, timeframe, start, None, warmup=WARMUP_BARS)
    if len(rows) < 3:
        return None
    bars = _to_bars(rows)
    end_probe = int(time.time())
    events = core.news_events(max(0, start - 7200), end_probe + 7200)
    news_windows = simulation.news_blackout_windows(events, bars)
    macro_series, macro_err = _macro_series(core, workspace, bars)
    if macro_err:
        print(f"forward: paper #{track_id} skipped ({macro_err})", flush=True)
        return None
    costs = simulation.live_costs(core, symbol)
    initial_equity = float(track.get("initial_equity") or 10_000.0)
    result = simulation.simulate(
        workspace,
        profile,
        bars,
        costs,
        start_ts=start,
        window_end_ts=None,
        max_trades=0,
        news_windows=news_windows,
        macro_series=macro_series,
        initial_equity=initial_equity,
        ignore_weekend_holding=True,
        ignore_overnight_holding=True,
    )
    trades = simulation.trade_payload(result, symbol, start, "paper")
    equity = result.equity[-1] if result.equity else initial_equity
    range_bars = [b for b in bars if b.ts > start]
    last_bar = range_bars[-1].ts if range_bars else start
    open_position = {}
    if result.open_trade is not None and bars:
        op = result.open_trade
        risk = abs(op.entry - op.initial_stop)
        unrealized = ((bars[-1].close - op.entry) * op.side / risk) if risk > 0 else 0.0
        open_position = {
            "side": "buy" if op.side > 0 else "sell",
            "entry": round(op.entry, 6),
            "stop": round(op.stop, 6),
            "target": round(op.target, 6),
            "opened_at": int(op.entry_ts),
            "unrealized_r": round(unrealized, 4),
        }
    core.record_paper_result(track_id, trades, last_bar, equity, open_position)
    return None


def poll_once(client=None) -> int:
    core = client or core_client
    updated = 0
    try:
        tests = core.replay_tests()
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print(f"forward: replay list skipped ({exc})", flush=True)
        tests = []
    try:
        tracks = core.paper_tracks()
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print(f"forward: paper list skipped ({exc})", flush=True)
        tracks = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = []
        for test in tests:
            futures.append(
                pool.submit(_guarded, _run_replay_test, test, core, "replay")
            )
        for track in tracks:
            futures.append(
                pool.submit(_guarded, _run_paper_track, track, core, "paper")
            )
        for future in futures:
            result = future.result()
            if result is not None:
                updated += 1
    return updated


def _guarded(fn, item: dict, core, kind: str):
    try:
        return fn(item, core)
    except (OSError, ValueError, KeyError, RuntimeError, TypeError) as exc:
        ident = item.get("id")
        print(f"forward: {kind} #{ident} skipped ({exc})", flush=True)
        return None


def main(stop_event: threading.Event | None = None, on_heartbeat=None) -> int:
    while not (stop_event and stop_event.is_set()):
        if on_heartbeat is not None:
            on_heartbeat()
        try:
            poll_once()
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            print(f"forward: poll skipped ({exc})", flush=True)
        if stop_event is not None:
            if stop_event.wait(INTERVAL_SECONDS):
                break
        else:
            time.sleep(INTERVAL_SECONDS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
