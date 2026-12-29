"""Deterministic strategy optimizer that seeds and refreshes canonical slots."""

from __future__ import annotations

import os
import threading
import time
import urllib.error
from datetime import UTC, datetime, timedelta

import core_client
import engine
import simulation

INTERVAL_SECONDS = float(os.environ.get("OPTIMIZER_INTERVAL", "20"))
WINDOW_SECONDS = 180 * 24 * 3600
WARMUP_BARS = 3000
STALE_RESEARCH_SECONDS = 7 * 24 * 3600
_LAST_SKIP: dict[str, str] = {}


def _skip(canonical: str, message: str) -> None:
    if _LAST_SKIP.get(canonical) == message:
        return
    _LAST_SKIP[canonical] = message
    print(message, flush=True)


def _clear_skip(canonical: str) -> None:
    _LAST_SKIP.pop(canonical, None)


CANDIDATE_LIBRARY = [
    {
        "period": 8,
        "z_entry": 2.0,
        "trend_ema": 400,
        "atr_ratio_cap": 1.2,
        "exit": {"stop_atr": 2.0, "reward_ratio": 2.0},
    },
    {
        "period": 5,
        "z_entry": 1.5,
        "trend_ema": 400,
        "session": "12:00-20:00",
        "exit": {"stop_atr": 1.5, "reward_ratio": 2.0},
    },
    {
        "period": 5,
        "z_entry": 1.5,
        "trend_ema": 200,
        "session": "13:00-21:00",
        "exit": {"stop_atr": 1.5, "reward_ratio": 1.5},
    },
    {
        "period": 8,
        "z_entry": 2.0,
        "trend_ema": 400,
        "atr_ratio_cap": 1.2,
        "exit": {"stop_atr": 2.0, "reward_ratio": 1.5},
    },
    {
        "period": 8,
        "z_entry": 2.0,
        "trend_ema": 100,
        "exit": {"stop_atr": 2.0, "reward_ratio": 1.5},
    },
    {
        "period": 10,
        "z_entry": 2.0,
        "trend_ema": 400,
        "atr_ratio_cap": 1.2,
        "exit": {"stop_atr": 2.0, "reward_ratio": 2.0},
    },
    {
        "period": 8,
        "z_entry": 1.8,
        "trend_ema": 100,
        "atr_ratio_cap": 1.2,
        "exit": {"stop_atr": 1.5, "reward_ratio": 1.5},
    },
    {
        "period": 5,
        "z_entry": 1.5,
        "trend_ema": 200,
        "session": "12:00-20:00",
        "exit": {"stop_atr": 2.0, "reward_ratio": 1.5},
    },
    {
        "period": 5,
        "z_entry": 1.5,
        "trend_ema": 0,
        "exit": {"stop_atr": 2.0, "reward_ratio": 1.5},
    },
    {
        "period": 8,
        "z_entry": 2.0,
        "trend_ema": 200,
        "exit": {"stop_atr": 2.0, "reward_ratio": 2.0},
    },
    {
        "period": 10,
        "z_entry": 2.0,
        "trend_ema": 400,
        "atr_ratio_cap": 1.2,
        "exit": {"stop_atr": 1.5, "reward_ratio": 2.0},
    },
    {
        "period": 5,
        "z_entry": 1.8,
        "trend_ema": 400,
        "atr_ratio_cap": 1.2,
        "exit": {"stop_atr": 1.5, "reward_ratio": 2.0},
    },
    {
        "period": 5,
        "z_entry": 1.5,
        "trend_ema": 100,
        "exit": {"stop_atr": 1.5, "reward_ratio": 1.5},
    },
    {
        "period": 8,
        "z_entry": 1.8,
        "trend_ema": 0,
        "exit": {"stop_atr": 2.0, "reward_ratio": 2.0},
    },
    {
        "period": 10,
        "z_entry": 2.0,
        "trend_ema": 400,
        "exit": {"stop_atr": 1.5, "reward_ratio": 1.5},
    },
    {
        "period": 5,
        "z_entry": 1.5,
        "trend_ema": 200,
        "atr_ratio_cap": 1.2,
        "exit": {"stop_atr": 2.0, "reward_ratio": 2.0},
    },
    {
        "period": 5,
        "z_entry": 1.5,
        "trend_ema": 200,
        "exit": {"stop_atr": 1.5, "reward_ratio": 1.5},
    },
    {
        "period": 5,
        "z_entry": 1.5,
        "trend_ema": 0,
        "session": "12:00-20:00",
        "exit": {"stop_atr": 1.5, "reward_ratio": 2.0},
    },
    {
        "period": 5,
        "z_entry": 1.5,
        "trend_ema": 0,
        "session": "13:00-21:00",
        "exit": {"stop_atr": 1.5, "reward_ratio": 2.0},
    },
    {
        "period": 5,
        "z_entry": 1.5,
        "trend_ema": 0,
        "session": "13:00-21:00",
        "exit": {"stop_atr": 1.5, "reward_ratio": 1.5},
    },
    {
        "period": 8,
        "z_entry": 1.8,
        "trend_ema": 200,
        "exit": {"stop_atr": 2.0, "reward_ratio": 2.0},
    },
    {
        "period": 5,
        "z_entry": 1.5,
        "trend_ema": 100,
        "atr_ratio_cap": 1.2,
        "exit": {"stop_atr": 1.5, "reward_ratio": 1.5},
    },
    {
        "period": 8,
        "z_entry": 1.8,
        "trend_ema": 0,
        "session": "12:00-20:00",
        "exit": {"stop_atr": 1.5, "reward_ratio": 1.5},
    },
    {
        "period": 8,
        "z_entry": 1.8,
        "trend_ema": 0,
        "session": "13:00-21:00",
        "exit": {"stop_atr": 1.5, "reward_ratio": 1.5},
    },
    {
        "period": 8,
        "z_entry": 1.8,
        "trend_ema": 400,
        "atr_ratio_cap": 1.2,
        "exit": {"stop_atr": 1.5, "reward_ratio": 2.0},
    },
    {
        "period": 8,
        "z_entry": 1.8,
        "trend_ema": 0,
        "session": "12:00-20:00",
        "exit": {"stop_atr": 2.0, "reward_ratio": 1.5},
    },
    {
        "period": 8,
        "z_entry": 1.8,
        "trend_ema": 100,
        "atr_ratio_cap": 1.2,
        "exit": {"stop_atr": 1.5, "reward_ratio": 1.5},
    },
    {
        "period": 8,
        "z_entry": 1.8,
        "trend_ema": 400,
        "exit": {"stop_atr": 1.5, "reward_ratio": 1.5},
    },
    {
        "period": 5,
        "z_entry": 1.8,
        "trend_ema": 400,
        "atr_ratio_cap": 1.2,
        "session": "12:00-20:00",
        "exit": {"stop_atr": 1.5, "reward_ratio": 2.0},
    },
    {
        "period": 8,
        "z_entry": 2.0,
        "trend_ema": 0,
        "exit": {"stop_atr": 1.5, "reward_ratio": 1.5},
    },
    {
        "period": 10,
        "z_entry": 2.5,
        "rsi_buy_max": 35.0,
        "rsi_sell_min": 65.0,
        "atr_ratio_cap": 1.2,
        "exit": {"stop_atr": 2.0, "reward_ratio": 2.0},
    },
    {
        "period": 10,
        "z_entry": 2.5,
        "rsi_buy_max": 35.0,
        "rsi_sell_min": 65.0,
        "exit": {"stop_atr": 2.0, "reward_ratio": 2.0},
    },
    {
        "family": "weekly-sniper",
        "trend_ema": 200,
        "fast_ema": 20,
        "rsi_period": 14,
        "rsi_pullback_max": 45.0,
        "atr_ratio_cap": 1.5,
        "exit": {
            "stop_atr": 1.5,
            "reward_ratio": 2.0,
            "be_trigger_r": 1.0,
            "max_hold_bars": 64,
        },
    },
    {
        "family": "weekly-sniper",
        "trend_ema": 400,
        "fast_ema": 20,
        "rsi_period": 14,
        "rsi_pullback_max": 45.0,
        "atr_ratio_cap": 1.2,
        "session": "12:00-20:00",
        "exit": {
            "stop_atr": 1.25,
            "reward_ratio": 1.5,
            "be_trigger_r": 1.0,
            "trail_atr": 1.0,
            "max_hold_bars": 32,
        },
    },
    {
        "family": "weekly-sniper",
        "trend_ema": 200,
        "fast_ema": 10,
        "rsi_period": 7,
        "rsi_pullback_max": 40.0,
        "session": "07:00-21:00",
        "exit": {
            "stop_atr": 1.0,
            "reward_ratio": 1.0,
            "be_trigger_r": 0.5,
            "max_hold_bars": 32,
        },
    },
    {
        "family": "weekly-sniper",
        "trend_ema": 100,
        "fast_ema": 20,
        "rsi_period": 14,
        "rsi_pullback_max": 50.0,
        "atr_ratio_cap": 1.2,
        "exit": {
            "stop_atr": 1.5,
            "reward_ratio": 2.0,
            "be_trigger_r": 1.0,
            "exit_on_reverse": True,
        },
    },
    {
        "family": "session-vwap",
        "mode": "band_fade",
        "start_min_et": 570,
        "end_min_et": 900,
        "band_mult": 2.0,
        "trend_ema": 100,
        "max_daily": 2,
        "exit": {
            "stop_atr": 2.0,
            "reward_ratio": 1.2,
            "max_hold_bars": 20,
        },
    },
    {
        "family": "session-vwap",
        "mode": "band_fade",
        "start_min_et": 570,
        "end_min_et": 900,
        "band_mult": 1.5,
        "trend_ema": 100,
        "max_daily": 2,
        "exit": {
            "stop_atr": 2.0,
            "reward_ratio": 1.5,
            "max_hold_bars": 20,
        },
    },
]


MAX_TRADING_DAYS_PER_REPLAY_WINDOW = 120


def _effective_target_trades(configured: int, max_trades_per_day: int) -> int:
    if configured <= 0 or max_trades_per_day <= 0:
        return configured
    return min(configured, max_trades_per_day * MAX_TRADING_DAYS_PER_REPLAY_WINDOW)


def _thresholds(settings: dict) -> dict:
    return {
        "n": int(settings.get("gate_target_trades") or 200),
        "exp": float(settings.get("gate_min_expectancy_r") or 0.0),
        "pf": float(settings.get("gate_min_profit_factor") or 0.0),
        "dd": float(settings.get("gate_max_drawdown_r") or 1e9),
        "last50": float(settings.get("gate_min_last50_r") or 0.0),
    }


def _profile(settings: dict) -> dict:
    return {
        "profile": settings.get("profile", "custom"),
        "max_risk_pct": float(settings.get("max_risk_pct") or 0.5),
        "daily_dd_pct": float(settings.get("daily_dd_pct") or 3.0),
        "weekly_dd_pct": float(settings.get("weekly_dd_pct") or 8.0),
        "kill_dd_pct": float(settings.get("kill_dd_pct") or 20.0),
        "max_positions": int(settings.get("max_positions") or 1),
        "max_consec_losses": int(settings.get("max_consec_losses") or 0),
        "dd_mode": settings.get("dd_mode", "trailing"),
        "profit_target_pct": 0.0,
        "no_weekend_holding": bool(settings.get("no_weekend_holding")),
        "no_overnight_holding": bool(settings.get("no_overnight_holding")),
        "gate_target_trades": int(settings.get("gate_target_trades") or 200),
        "gate_min_expectancy_r": _thresholds(settings)["exp"],
        "gate_min_profit_factor": _thresholds(settings)["pf"],
        "gate_max_drawdown_r": _thresholds(settings)["dd"],
        "gate_min_last50_r": _thresholds(settings)["last50"],
    }


def _metrics(rs: list[float]) -> dict:
    n = len(rs)
    if n == 0:
        return {"n": 0, "exp": 0.0, "pf": 0.0, "dd": 0.0, "last50": 0.0, "wr": 0.0}
    wins = sum(r for r in rs if r > 0)
    losses = -sum(r for r in rs if r < 0)
    eq = 0.0
    peak = 0.0
    dd = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    tail = rs[-50:]
    return {
        "n": n,
        "exp": sum(rs) / n,
        "pf": wins / losses if losses > 0 else 99.0,
        "dd": dd,
        "last50": sum(tail) / len(tail),
        "wr": 100.0 * sum(1 for r in rs if r > 0) / n,
    }


def _passed(m: dict, th: dict) -> bool:
    return (
        m["n"] >= th["n"]
        and m["exp"] >= th["exp"]
        and m["pf"] >= th["pf"]
        and m["dd"] <= th["dd"]
        and m["last50"] >= th["last50"]
    )


def _parse_ts(value) -> float:
    if not value:
        return 0.0
    try:
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.timestamp()
    except ValueError:
        return 0.0


def _costs_for(symbol: str, info: dict | None = None) -> engine.Costs:
    if isinstance(info, dict) and "tick_size" in info and "tick_value" in info:
        try:
            tick = core_client.price(symbol)
        except (
            OSError,
            ValueError,
            KeyError,
            RuntimeError,
            TypeError,
        ) as exc:
            raise simulation.CostsUnavailable(
                f"price unavailable for {symbol}: {exc}"
            ) from exc
        return simulation.costs_from_payloads(symbol, tick, info)
    return simulation.live_costs(core_client, symbol)


def _bars(rows: list[dict]) -> list[engine.Bar]:
    import engine

    return [
        engine.Bar(
            ts=int(r["ts"]),
            open=float(r["open"]),
            high=float(r["high"]),
            low=float(r["low"]),
            close=float(r["close"]),
            volume=int(r.get("volume") or 0),
        )
        for r in rows
    ]


def _windows(symbol: str, bars: list[engine.Bar], timeframe: str) -> list[dict]:
    if len(bars) < 200:
        return []
    end_ts = bars[-1].ts
    out = []
    for slot in range(2):
        end = end_ts - slot * WINDOW_SECONDS
        start = end - WINDOW_SECONDS
        idx_end = next((i for i, b in enumerate(bars) if b.ts > end), len(bars))
        idx = next((i for i, b in enumerate(bars) if b.ts > start), idx_end)
        if idx_end - idx < 100:
            continue
        window = bars[max(0, idx - WARMUP_BARS) : idx_end]
        coverage_getter = getattr(core_client, "news_coverage", None)
        if not callable(coverage_getter) or not coverage_getter(start, end):
            raise ValueError("optimizer: news_calendar_coverage_missing")
        events = core_client.news_events(max(0, start - 7200), end + 7200)
        out.append(
            {
                "symbol": symbol,
                "timeframe": timeframe,
                "start": start,
                "end": end,
                "bars": window,
                "news": simulation.news_blackout_windows(events, window),
            }
        )
    return out


def _week_monday(ts: int, session_start_utc: str = "") -> datetime:
    minutes = engine._session_start_minutes(session_start_utc)
    shifted = datetime.fromtimestamp(int(ts) - minutes * 60, tz=UTC).date()
    return datetime.combine(
        shifted - timedelta(days=shifted.weekday()), datetime.min.time(), tzinfo=UTC
    )


def _weekly_metrics(
    trades: list,
    window_start: float,
    window_end: float,
    session_start_utc: str = "",
) -> dict:
    if not trades:
        return {
            "weekly_avg": 0.0,
            "weekly_worst": 0.0,
            "weeks_with_trades": 0,
            "trades_per_day": 0.0,
        }
    weeks: dict[float, float] = {}
    for trade in trades:
        monday = _week_monday(trade.exit_ts, session_start_utc).timestamp()
        weeks[monday] = weeks.get(monday, 0.0) + trade.r_multiple
    first = min(weeks)
    last = max(weeks)
    week_span = max(1, int((last - first) // (7 * 86400)) + 1)
    weekly_values = [weeks.get(first + i * 7 * 86400, 0.0) for i in range(week_span)]
    span_days = max(1.0, (float(window_end) - float(window_start)) / 86400.0)
    return {
        "weekly_avg": sum(t.r_multiple for t in trades) / float(week_span),
        "weekly_worst": min(weekly_values),
        "weeks_with_trades": len(weeks),
        "trades_per_day": len(trades) / span_days,
    }


def _score_metrics(results: list[dict], effective_th: dict) -> float:
    recent = results[0]
    avg_exp = sum(m["exp"] for m in results) / len(results)
    avg_pf = sum(min(m["pf"], 3.0) for m in results) / len(results)
    avg_dd = sum(m["dd"] for m in results) / len(results)
    avg_weekly = sum(m["weekly_avg"] for m in results) / len(results)
    worst_weekly = min(m["weekly_worst"] for m in results)
    pass_count = sum(1 for m in results if _passed(m, effective_th))
    sample_gap = max(0, effective_th["n"] - recent["n"])
    score = (
        pass_count * 100.0
        + (50.0 if _passed(recent, effective_th) else 0.0)
        + recent["weekly_avg"] * 60.0
        + avg_weekly * 30.0
        + recent["wr"] * 0.4
        + recent["exp"] * 20.0
        + avg_exp * 10.0
        + avg_pf * 3.0
        + recent["trades_per_day"] * 5.0
        - avg_dd * 0.2
        - recent["dd"] * 0.1
        + worst_weekly * 5.0
        - sample_gap * 0.5
    )
    if recent["last50"] < effective_th["last50"]:
        score -= 20.0
    return score


def _evaluate_candidate(
    candidate: dict,
    windows: list[dict],
    costs: engine.Costs,
    settings: dict,
    profile: dict,
    th: dict,
) -> tuple[float, list[dict]]:
    session = str(candidate.get("session") or "")
    if "-" in session:
        start, end = session.split("-", 1)
    else:
        start, end = "", ""
    family = str(candidate.get("family") or "mean-reversion")
    max_trades_per_day = int(candidate.get("max_trades_per_day") or 1)
    params = {
        k: v
        for k, v in candidate.items()
        if k not in ("session", "family", "max_trades_per_day")
    }
    params["risk_pct"] = 0.25
    params["max_trades_per_day"] = max_trades_per_day
    workspace = {
        "symbol": "symbol",
        "timeframe": "M15",
        "instrument": "XAUUSD",
        "strategy_family": family,
        "params": params,
        "session_start_utc": start,
        "session_end_utc": end,
    }
    effective_th = dict(th)
    effective_th["n"] = _effective_target_trades(th["n"], max_trades_per_day)
    results = []
    for win in windows:
        ws = dict(workspace)
        ws["symbol"] = win["symbol"]
        ws["timeframe"] = win["timeframe"]
        res = simulation.simulate(
            ws,
            profile,
            win["bars"],
            costs,
            start_ts=win["start"],
            window_end_ts=win["end"],
            max_trades=effective_th["n"],
            news_windows=win["news"],
            initial_equity=10_000.0,
        )
        trades = [t for t in res.trades if t.entry_ts > win["start"]]
        metrics = _metrics([t.r_multiple for t in trades])
        metrics.update(_weekly_metrics(trades, win["start"], win["end"], start))
        metrics["target"] = effective_th["n"]
        results.append(metrics)
    if not results:
        return -1e9, []
    return _score_metrics(results, effective_th), results


def _active_workspaces(canonical: str, workspaces: list[dict]) -> list[dict]:
    return [
        w
        for w in workspaces
        if str(w.get("instrument") or "").upper() == canonical
        and w.get("status") in ("draft", "paper", "live")
    ]


def _pending_replay(symbol: str) -> bool:
    try:
        tests = core_client.replay_tests()
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ):
        return False
    for test in tests:
        ws = test.get("workspace") or {}
        if str(ws.get("symbol") or "") == symbol:
            return True
    return False


def poll_once() -> int:
    state_getter = getattr(core_client, "state", None)
    if callable(state_getter):
        try:
            core_state = state_getter()
        except (
            OSError,
            ValueError,
            KeyError,
            RuntimeError,
            TypeError,
            ArithmeticError,
        ):
            core_state = {}
        if isinstance(core_state, dict) and core_state.get("bootstrap_ready") is False:
            print("optimizer: waiting for default paper slots bootstrap", flush=True)
            return 0
    try:
        symbols = core_client.canonical_symbols()
        workspaces = core_client.workspaces()
        settings = core_client.settings()
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        print(f"optimizer: core unavailable ({exc})", flush=True)
        return 0
    th = _thresholds(settings)
    profile = _profile(settings)
    try:
        cursor_rows = core_client.replay_cursors()
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        _skip("replay_cursors", f"optimizer: replay cursors unavailable ({exc})")
        return 0
    cursors = {
        (
            str(c.get("symbol") or ""),
            str(c.get("timeframe") or "").strip().upper() or "M15",
        ): c
        for c in cursor_rows
    }
    created = 0
    for info in symbols:
        canonical = str(info.get("canonical") or "").upper()
        symbol = str(info.get("broker_symbol") or "")
        if not info.get("resolved") or not canonical or not symbol:
            print(f"optimizer: {canonical or '?'} unresolved, skipping", flush=True)
            continue
        active = _active_workspaces(canonical, workspaces)
        if any(w.get("status") == "live" for w in active):
            continue
        if _pending_replay(symbol):
            continue
        need_candidate = True
        for ws in active:
            if ws.get("status") == "draft":
                need_candidate = False
                break
            if ws.get("status") == "paper":
                try:
                    verdict = core_client.gate(int(ws["id"]))
                except (
                    OSError,
                    ValueError,
                    KeyError,
                    RuntimeError,
                    TypeError,
                    ArithmeticError,
                ):
                    verdict = {}
                if verdict.get("pass"):
                    need_candidate = False
                    break
        if not need_candidate:
            continue
        cursor_row = cursors.get((symbol, "M15"))
        if cursor_row is None:
            _skip(
                canonical,
                f"optimizer: {canonical} skipped (replay cursor missing for "
                f"{symbol}/M15; run replay backfill first)",
            )
            continue
        cursor_ts = _parse_ts(cursor_row.get("replay_cursor_ts"))
        latest_ts = _parse_ts(cursor_row.get("realtime_cursor_ts"))
        if cursor_ts <= 0 or latest_ts <= 0:
            _skip(
                canonical,
                f"optimizer: {canonical} skipped (invalid replay cursor timestamps)",
            )
            continue
        if cursor_ts + 180 * 86400 > latest_ts + 86400:
            _skip(
                canonical,
                f"optimizer: {canonical} skipped (insufficient replay runway: "
                f"cursor={cursor_row.get('replay_cursor_ts')} "
                f"latest={cursor_row.get('realtime_cursor_ts')})",
            )
            continue
        try:
            try:
                rows = core_client.research_bars(canonical, "M15", 45000)
            except urllib.error.HTTPError as exc:
                try:
                    exc.read()
                    exc.close()
                except (AttributeError, OSError, ValueError):
                    pass
                if exc.code == 409:
                    _skip(
                        canonical,
                        f"optimizer: {canonical} skipped (replay cursor missing for "
                        f"{symbol}/M15; run replay backfill first)",
                    )
                    continue
                raise
            if len(rows) < 500:
                _skip(
                    canonical,
                    f"optimizer: {canonical} research bars insufficient ({len(rows)})",
                )
                continue
            bars = _bars(rows)
            if not bars:
                _skip(canonical, f"optimizer: {canonical} research bars empty")
                continue
            if bars[-1].ts < cursor_ts - STALE_RESEARCH_SECONDS:
                _skip(
                    canonical,
                    f"optimizer: {canonical} skipped (research bars stale: "
                    f"last={bars[-1].ts} cursor={cursor_row.get('replay_cursor_ts')})",
                )
                continue
            windows = _windows(canonical, bars, "M15")
            if not windows:
                _skip(
                    canonical,
                    f"optimizer: {canonical} no replay-sized research windows",
                )
                continue
            if "swap_long" in info or "swap_short" in info:
                costs = _costs_for(symbol, info)
            else:
                costs = _costs_for(symbol)
            best = None
            for candidate in CANDIDATE_LIBRARY:
                score, results = _evaluate_candidate(
                    candidate, windows, costs, settings, profile, th
                )
                if best is None or score > best[0]:
                    best = (score, candidate, results)
            if best is None:
                continue
            score, candidate, results = best
            trial = int(time.time()) % 99991 or 1
            day = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
            candidate_family = str(candidate.get("family") or "mean-reversion")
            candidate_params = {
                k: v for k, v in candidate.items() if k not in ("session", "family")
            }
            config = {
                "instrument": canonical,
                "broker_symbol": symbol,
                "timeframe": "M15",
                "session_start_utc": "00:00",
                "session_end_utc": "23:59",
                "target_wr": 80.0,
                "target_rr": 2.0,
                "daily_dd_pct": min(3.2, float(settings.get("daily_dd_pct") or 3.0)),
                "strategy_family": candidate_family,
                "params": {
                    **candidate_params,
                    "max_trades_per_day": int(candidate.get("max_trades_per_day") or 1),
                    "risk_pct": 0.25,
                    "optimizer_trial": trial,
                },
            }
            session = str(candidate.get("session") or "")
            if "-" in session:
                config["session_start_utc"], config["session_end_utc"] = session.split(
                    "-", 1
                )
            body = {
                "name": f"auto-{canonical.lower()}-{day}",
                "created_by": "auto-optimizer",
                "auto_generated": True,
                "config": config,
            }
            result = core_client._request("POST", "/api/workspaces", body, timeout=30.0)
            created += 1
            _clear_skip(canonical)
            recent = results[0]
            print(
                f"optimizer: created workspace #{result.get('id')} {canonical} "
                f"score={score:.2f} research n={recent['n']} exp={recent['exp']:+.3f} "
                f"pf={recent['pf']:.2f} dd={recent['dd']:.1f}",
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
            _skip(canonical, f"optimizer: {canonical} skipped ({exc})")
    return created


def main(stop_event: threading.Event | None = None, on_heartbeat=None) -> int:
    last_success = 0.0
    while not (stop_event and stop_event.is_set()):
        if on_heartbeat is not None:
            on_heartbeat()
        try:
            if time.time() - last_success >= INTERVAL_SECONDS:
                poll_once()
                last_success = time.time()
        except (
            OSError,
            ValueError,
            KeyError,
            RuntimeError,
            TypeError,
            ArithmeticError,
        ) as exc:
            print(f"optimizer: poll skipped ({exc})", flush=True)
        if stop_event is not None:
            if stop_event.wait(5.0):
                break
        else:
            time.sleep(5.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
