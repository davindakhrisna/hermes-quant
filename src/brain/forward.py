"""Parallel replay gate + continuous paper-track worker.

Replay tests are the promotion gate: each workspace consumes the next 180-day
window from its per symbol/timeframe monotonic cursor, executes the full
simulated runner, and core recomputes the profile-owned gate from durable
trades. Paper tracks run continuously on live bars for every active workspace
(including the live symbol as shadow) and never gate promotion.
"""

from __future__ import annotations

import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import core_client
import simulation
from engine import Bar, Costs, run
from macro.bias import macro_series_for_bars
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
    return simulation.live_costs(client, symbol)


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
    macro_series, macro_error = _macro_series(
        core, workspace, bars, required_start_ts=start_ts
    )
    if macro_error:
        raise ValueError(macro_error)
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


def _macro_series(
    core,
    workspace: dict,
    bars: list[Bar],
    *,
    required_start_ts: int | None = None,
) -> tuple[object, str]:
    try:
        spec = parse_strategy_spec(
            workspace.get("params") or {},
            str(workspace.get("strategy_family") or "donchian-breakout"),
        )
    except (ValueError, TypeError, KeyError, OverflowError) as exc:
        return None, f"strategy_spec_invalid_for_gate: {exc}"
    if spec.regime_filter.macro_bias_mode != "filter_opposing":
        return None, ""
    instrument = str(workspace.get("instrument") or "BTCUSD").upper()
    history = getattr(core, "macro_history", None)
    if not callable(history):
        return None, "macro_history_unavailable_for_filter_opposing"
    try:
        snaps = history(instrument, limit=1000)
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        return None, f"macro_history_unavailable_for_filter_opposing: {exc}"
    return macro_series_for_bars(
        bars,
        snaps,
        spec.regime_filter.macro_bias_mode,
        required_start_ts=required_start_ts,
    )


def _record_replay_failure(
    core, test_id: int, start: int, error: str, last_bar: int | None = None
) -> None:
    core.record_replay_result(
        test_id,
        [],
        int(last_bar if last_bar is not None else start),
        True,
        error,
    )
    print(f"forward: replay #{test_id} failed closed: {error}", flush=True)


def _record_paper_failure(
    core,
    track_id: int,
    track: dict,
    start: int,
    initial_equity: float,
    reason: str,
) -> None:
    print(f"forward: paper #{track_id} failed closed: {reason}", flush=True)
    metrics = track.get("metrics")
    prior_n = 0
    if isinstance(metrics, dict):
        try:
            prior_n = int(metrics.get("n") or 0)
        except (TypeError, ValueError, OverflowError):
            prior_n = 0
    if prior_n == 0:
        try:
            core.record_paper_result(
                track_id, [], int(start), float(initial_equity), {}
            )
        except (
            OSError,
            ValueError,
            KeyError,
            RuntimeError,
            TypeError,
            ArithmeticError,
        ) as exc:
            print(
                f"forward: paper #{track_id} failure record skipped ({exc})",
                flush=True,
            )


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
        _record_replay_failure(core, test_id, start, "replay_window_ahead_of_clock")
        return None
    coverage_getter = getattr(core, "news_coverage", None)
    if not callable(coverage_getter):
        _record_replay_failure(core, test_id, start, "news_coverage_unavailable")
        return None
    try:
        covered = bool(coverage_getter(start, end))
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        _record_replay_failure(
            core, test_id, start, f"news_coverage_unavailable: {exc}"
        )
        return None
    if not covered:
        _record_replay_failure(core, test_id, start, "news_calendar_coverage_missing")
        return None
    rows_getter = getattr(core, "replay_bars", None)
    if not callable(rows_getter):
        _record_replay_failure(core, test_id, start, "replay_bars_unavailable")
        return None
    try:
        rows = rows_getter(symbol, timeframe, start, end, warmup=WARMUP_BARS)
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        _record_replay_failure(core, test_id, start, f"replay_bars_unavailable: {exc}")
        return None
    if len(rows) < 3:
        error = "replay_bars_missing" if not rows else "replay_bars_insufficient"
        _record_replay_failure(core, test_id, start, error)
        return None
    try:
        bars = _to_bars(rows)
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        _record_replay_failure(core, test_id, start, f"replay_bars_invalid: {exc}")
        return None
    events_getter = getattr(core, "news_events", None)
    if not callable(events_getter):
        _record_replay_failure(core, test_id, start, "news_events_unavailable")
        return None
    try:
        events = events_getter(max(0, start - 7200), end + 7200)
        news_windows = simulation.news_blackout_windows(events, bars)
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        _record_replay_failure(core, test_id, start, f"news_events_unavailable: {exc}")
        return None
    macro_series, macro_err = _macro_series(
        core, workspace, bars, required_start_ts=start
    )
    if macro_err:
        _record_replay_failure(core, test_id, start, macro_err)
        return None
    try:
        costs = simulation.live_costs(core, symbol)
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        _record_replay_failure(core, test_id, start, f"costs_unavailable: {exc}")
        return None
    try:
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
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        _record_replay_failure(core, test_id, start, f"simulation_failed: {exc}")
        return None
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
    try:
        initial_equity = float(track.get("initial_equity") or 10_000.0)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(initial_equity) or initial_equity <= 0:
        return None
    try:
        rows = core.replay_bars(symbol, timeframe, start, None, warmup=WARMUP_BARS)
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        _record_paper_failure(
            core,
            track_id,
            track,
            start,
            initial_equity,
            f"replay_bars_unavailable: {exc}",
        )
        return None
    if len(rows) < 3:
        error = "paper_bars_missing" if not rows else "paper_bars_insufficient"
        _record_paper_failure(core, track_id, track, start, initial_equity, error)
        return None
    try:
        bars = _to_bars(rows)
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        _record_paper_failure(
            core,
            track_id,
            track,
            start,
            initial_equity,
            f"paper_bars_invalid: {exc}",
        )
        return None
    end_probe = int(time.time())
    coverage_getter = getattr(core, "news_coverage", None)
    if not callable(coverage_getter):
        _record_paper_failure(
            core,
            track_id,
            track,
            start,
            initial_equity,
            "news_coverage_unavailable",
        )
        return None
    try:
        covered = bool(coverage_getter(start, end_probe))
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        _record_paper_failure(
            core,
            track_id,
            track,
            start,
            initial_equity,
            f"news_coverage_unavailable: {exc}",
        )
        return None
    if not covered:
        _record_paper_failure(
            core,
            track_id,
            track,
            start,
            initial_equity,
            "news_calendar_coverage_missing",
        )
        return None
    try:
        events = core.news_events(max(0, start - 7200), end_probe + 7200)
        news_windows = simulation.news_blackout_windows(events, bars)
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        _record_paper_failure(
            core,
            track_id,
            track,
            start,
            initial_equity,
            f"news_events_unavailable: {exc}",
        )
        return None
    macro_series, macro_err = _macro_series(
        core, workspace, bars, required_start_ts=start
    )
    if macro_err:
        _record_paper_failure(core, track_id, track, start, initial_equity, macro_err)
        return None
    try:
        costs = simulation.live_costs(core, symbol)
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        _record_paper_failure(
            core,
            track_id,
            track,
            start,
            initial_equity,
            f"costs_unavailable: {exc}",
        )
        return None
    try:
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
        )
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        _record_paper_failure(
            core,
            track_id,
            track,
            start,
            initial_equity,
            f"simulation_failed: {exc}",
        )
        return None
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
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        print(f"forward: replay list skipped ({exc})", flush=True)
        tests = []
    try:
        tracks = core.paper_tracks()
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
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
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        ident = item.get("id")
        print(f"forward: {kind} #{ident} skipped ({exc})", flush=True)
        return None


def main(stop_event: threading.Event | None = None, on_heartbeat=None) -> int:
    while not (stop_event and stop_event.is_set()):
        if on_heartbeat is not None:
            on_heartbeat()
        try:
            poll_once()
        except (
            OSError,
            ValueError,
            KeyError,
            RuntimeError,
            TypeError,
            ArithmeticError,
        ) as exc:
            print(f"forward: poll skipped ({exc})", flush=True)
        if stop_event is not None:
            if stop_event.wait(INTERVAL_SECONDS):
                break
        else:
            time.sleep(INTERVAL_SECONDS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
