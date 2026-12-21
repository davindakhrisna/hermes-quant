"""Pull-based Autonomous RSI Orchestrator & Deterministic Promotion Gate.

Replaces the legacy 3-6 combo win-rate grid search with:
1. R-based deterministic triggering scoped strictly to live_workspace_id
   (evaluator.py + enriched postmortem clusters + anti-spam cooldown).
2. Compact Stage-2 Context Packet served at GET /rsi/pending for Hermes cron.
3. Hard code-enforced Stage-4 + Stage-6 promotion gate at POST /rsi/propose-draft:
   - Requires explicit risk_audit_verdict == 'PASS', hypothesis, and evidence anchors
   - Runs 5-fixture synthetic validator (validate_strategy)
   - Runs Walk-Forward (WFO) + live workspace parity + Multiple-Testing Hurdle
   - Creates immutable `draft` workspace (created_by='rsi-agent') ONLY on pass
   - Stores strategy_hypothesis KnowledgeCard in HybridKnowledgeStore
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime

from backtest.wfo import evaluate_wfo_gate, walk_forward
from engine import Bar, Costs
from evaluator import (
    MIN_PROFIT_FACTOR,
    REVIEW_DRAWDOWN_PCT,
    TARGET_EXPECTANCY_R,
    from_rs,
)
from knowledge import HybridKnowledgeStore, KnowledgeCard, make_card_id
from macro.bias import align_macro_to_bars
from rsi.market_snapshot import build_market_snapshot
from strategies.families import ALL_FAMILIES
from strategies.spec import parse_strategy_spec
from strategies.validator import validate_strategy
from strategy import make_strategy

DEFAULT_MIN_SAMPLE = 15  # Phased RSI Ladder Phase 1 (fast falsification)
CONVERGENCE_SAMPLE = 35  # Phased RSI Ladder Phase 2 (R-gate + WR/RR convergence)
SAMPLING_MILESTONES = (15, 35, 75, 120, 160, 200)
COOLDOWN_NEW_TRADES = 10
POST_GATE_COOLDOWN_TRADES = 25


def _live_trades(client, limit: int = 500) -> list[dict]:
    try:
        return client.trades(limit, scope="live")
    except TypeError:
        return client.trades(limit)


def _milestone_bucket(sample_size: int) -> int:
    bucket = 0
    for m in SAMPLING_MILESTONES:
        if sample_size >= m:
            bucket = m
    return bucket


def _in_cooldown(cycles: list[dict], live_id: int, sample_size: int) -> bool:
    prev_samples = [
        int(row.get("sample_size") or 0)
        for row in cycles
        if int(row.get("live_workspace_id") or 0) == live_id
    ]
    if not prev_samples:
        return False
    last_n = max(prev_samples)
    min_gap = POST_GATE_COOLDOWN_TRADES if sample_size >= 200 else COOLDOWN_NEW_TRADES
    return (sample_size - last_n) < min_gap


def build_sampling_ladder(rs: list[float], workspace: dict, metrics) -> dict:
    """Summarize Phased RSI Ladder progress (15 -> 35 -> 75 -> 120 -> 160 -> 200)."""
    n = len(rs)
    reached = _milestone_bucket(n)
    next_m = next((m for m in SAMPLING_MILESTONES if n < m), 200)
    if n < SAMPLING_MILESTONES[0]:
        phase = "collecting_bootstrap"
    elif n < CONVERGENCE_SAMPLE:
        phase = "fast_falsification"
    elif n < 200:
        phase = "active_sampling"
    else:
        phase = "gate_ready"

    target_wr = float(workspace.get("target_wr") or 0.0)
    target_rr = float(workspace.get("target_rr") or 1.5)
    breakeven_wr = round(100.0 / (1.0 + target_rr), 1) if target_rr > 0 else 50.0
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r < 0]
    realized_wr = round(100.0 * len(wins) / n, 1) if n else 0.0
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = abs(sum(losses) / len(losses)) if losses else 0.0
    if wins and losses:
        realized_rr = round(avg_win / avg_loss, 2)
    elif wins:
        realized_rr = round(avg_win, 2)
    else:
        realized_rr = 0.0

    meets_wr = target_wr <= 0 or realized_wr >= target_wr
    meets_rr = target_rr <= 0 or realized_rr == 0.0 or realized_rr >= target_rr * 0.85
    meets_expectations = (
        n >= SAMPLING_MILESTONES[0]
        and metrics.expectancy_r >= TARGET_EXPECTANCY_R
        and metrics.profit_factor >= MIN_PROFIT_FACTOR
        and meets_wr
        and meets_rr
    )
    expectancy_upper_95 = float("inf")
    wr_upper_95 = 100.0
    last50_upper_95 = float("inf")
    if n >= 2:
        mean_r = sum(rs) / n
        variance = sum((r - mean_r) ** 2 for r in rs) / (n - 1)
        std_r = math.sqrt(max(0.0, variance))
        expectancy_upper_95 = mean_r + 1.645 * std_r / math.sqrt(n)
        p = max(0.0, min(1.0, len(wins) / n))
        wr_upper_95 = 100.0 * (p + 1.645 * math.sqrt(p * (1.0 - p) / n))
    tail = rs[-50:]
    if len(tail) >= 2:
        mean_tail = sum(tail) / len(tail)
        tail_var = sum((r - mean_tail) ** 2 for r in tail) / (len(tail) - 1)
        tail_std = math.sqrt(max(0.0, tail_var))
        last50_upper_95 = mean_tail + 1.645 * tail_std / math.sqrt(len(tail))
    elif len(tail) == 1:
        last50_upper_95 = tail[0]
    return {
        "milestones": list(SAMPLING_MILESTONES),
        "current_n": n,
        "target_n": 200,
        "reached_milestone": reached,
        "next_milestone": next_m,
        "phase": phase,
        "target_wr": round(target_wr, 1),
        "target_rr": round(target_rr, 2),
        "breakeven_wr": breakeven_wr,
        "realized_wr": realized_wr,
        "realized_rr": realized_rr,
        "expectancy_upper_95": round(expectancy_upper_95, 4)
        if math.isfinite(expectancy_upper_95)
        else 999.0,
        "wr_upper_95": round(wr_upper_95, 1),
        "last50_upper_95": round(last50_upper_95, 4)
        if math.isfinite(last50_upper_95)
        else 999.0,
        "meets_expectations": meets_expectations,
    }


def _safe_metrics_dict(metrics) -> dict:
    data = asdict(metrics)
    for key, val in list(data.items()):
        if isinstance(val, float) and not math.isfinite(val):
            data[key] = 999.0 if val > 0 else 0.0
    return data


def _parse_iso(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed
    except ValueError:
        return None


def _historical_rsi_packet(client) -> dict | None:
    if not callable(getattr(client, "workspaces", None)) or not callable(
        getattr(client, "replay_tests_all", None)
    ):
        return None
    try:
        workspaces = list(client.workspaces() or [])
        tests = list(client.replay_tests_all() or [])
        cycles = list(client.rsi_cycles() or [])
    except (OSError, ValueError, KeyError, RuntimeError):
        return None
    if any(w.get("status") == "draft" for w in workspaces):
        return None
    live_instruments = {
        str(w.get("instrument") or "").upper()
        for w in workspaces
        if w.get("status") == "live"
    }
    slots_by_instrument = {
        str(w.get("instrument") or "").upper(): w
        for w in workspaces
        if w.get("status") in ("paper", "live")
    }
    failed = [
        t
        for t in tests
        if t.get("status") == "failed"
        and str((t.get("workspace") or {}).get("instrument") or "")
    ]
    failed.sort(
        key=lambda t: (
            _parse_iso(t.get("finished_at") or t.get("created_at"))
            or datetime.min.replace(tzinfo=UTC),
            int(t.get("id") or 0),
        ),
        reverse=True,
    )
    for test in failed:
        ws = test.get("workspace") or {}
        instrument = str(ws.get("instrument") or "").upper()
        timeframe = str(ws.get("timeframe") or "M15")
        if instrument in live_instruments:
            continue
        slot = slots_by_instrument.get(instrument)
        if slot:
            try:
                if client.gate(int(slot["id"])).get("pass"):
                    continue
            except (OSError, ValueError, KeyError, RuntimeError):
                pass
        finished = _parse_iso(test.get("finished_at") or test.get("created_at"))
        handled = False
        for cycle in cycles:
            if (
                str(cycle.get("instrument") or "").upper() != instrument
                or str(cycle.get("timeframe") or "") != timeframe
            ):
                continue
            created = _parse_iso(cycle.get("created_at"))
            if created and finished and created >= finished:
                handled = True
                break
        if handled:
            continue
        if slot:
            workspace = dict(slot)
            workspace_id = int(slot.get("id") or 0)
            slot_status = str(slot.get("status") or "paper")
        else:
            workspace_id = 0
            slot_status = "none"
            workspace = {
                "id": 0,
                "instrument": instrument,
                "symbol": str(ws.get("symbol") or instrument),
                "timeframe": timeframe,
                "session_start_utc": "00:00",
                "session_end_utc": "23:59",
                "target_wr": 60.0,
                "target_rr": 2.0,
                "daily_dd_pct": 3.0,
                "strategy_family": str(ws.get("strategy_family") or "mean-reversion"),
                "params": {},
            }
        try:
            snapshot = build_market_snapshot(
                client, workspace["symbol"], timeframe, limit=200
            )
        except (OSError, ValueError, KeyError, RuntimeError):
            snapshot = {}
        try:
            lessons = HybridKnowledgeStore(client).search(
                query=f"{instrument} {ws.get('strategy_family', '')} failure falsified",
                tickers=[instrument],
                card_types=["falsification_lesson"],
                limit=5,
                detail="summary",
            )["cards"]
        except (OSError, ValueError, KeyError, RuntimeError):
            lessons = []
        reasons = list(test.get("reasons") or [])
        metrics = test.get("metrics") or {}
        trials = sum(
            1
            for c in cycles
            if str(c.get("instrument") or "").upper() == instrument
            and str(c.get("timeframe") or "") == timeframe
        )
        return {
            "pending": True,
            "warning": False,
            "warning_reasons": [],
            "live_workspace_id": workspace_id,
            "workspace_id": workspace_id,
            "slot_status": slot_status,
            "instrument": instrument,
            "timeframe": timeframe,
            "symbol": workspace["symbol"],
            "failed_replay_test_id": test.get("id"),
            "trigger_reasons": ["historical_gate_failed", *reasons[:3]],
            "trials_so_far": trials,
            "workspace": workspace,
            "metrics": metrics,
            "sampling_ladder": {
                "phase": "historical_falsification",
                "current_n": int(metrics.get("n") or 0),
                "target_n": int(test.get("target") or 200),
                "meets_expectations": False,
            },
            "postmortem_counts": {},
            "macro_bias": {
                "instrument": instrument,
                "stale": True,
                "directional_bias": 0.0,
            },
            "market_snapshot": snapshot,
            "falsification_lessons": lessons,
            "historical_reasons": reasons,
        }
    return None


def evaluate_rsi_trigger(
    client,
    min_sample: int = DEFAULT_MIN_SAMPLE,
    _slot: dict | None = None,
) -> dict:
    """Evaluate all active paper/live slots and return the first pending cycle."""
    if _slot is None:
        slots = []
        getter = getattr(client, "slots", None)
        if callable(getter):
            try:
                slots = list(getter() or [])
            except (OSError, ValueError, KeyError, RuntimeError):
                slots = []
        warning_packet = None
        for slot in slots:
            packet = evaluate_rsi_trigger(client, min_sample=min_sample, _slot=slot)
            if packet.get("pending"):
                return packet
            if warning_packet is None and packet.get("warning"):
                warning_packet = packet
        historical = _historical_rsi_packet(client)
        if historical and historical.get("pending"):
            return historical
        if slots:
            return warning_packet or {
                "pending": False,
                "reason": "healthy_or_collecting",
                "slots_checked": len(slots),
            }

    if _slot is not None:
        live_id = int(_slot.get("id") or 0)
        workspace = _slot.get("workspace") or _slot
        if not live_id:
            return {"pending": False, "reason": "invalid_slot"}
        trades = list(_slot.get("trades") or [])
    else:
        state = client.state()
        live_id = int(state.get("live_workspace_id") or 0)
        if not live_id:
            return {"pending": False, "reason": "no_live_workspace"}
        workspace = client.workspace()
        # GET /api/trades returns closed_at DESC; reverse to chronological ASC so
        # last_50_expectancy_r and drawdown equity curve run forward in time.
        trades = list(reversed(_live_trades(client, 500)))
    rs = [float(t.get("r_multiple") or 0.0) for t in trades]
    metrics = from_rs(rs)

    try:
        cycles = client.rsi_cycles()
    except (OSError, ValueError, KeyError, RuntimeError):
        cycles = []

    ladder = build_sampling_ladder(rs, workspace, metrics)

    if _in_cooldown(cycles, live_id, metrics.n):
        return {
            "pending": False,
            "reason": "cooldown_active",
            "live_workspace_id": live_id,
            "sample_size": metrics.n,
            "metrics": _safe_metrics_dict(metrics),
            "sampling_ladder": ladder,
        }

    postmortems = client.postmortems(50)
    recent_pm = postmortems[:10]
    pm_counts = dict(Counter(str(p.get("category") or "unknown") for p in postmortems))
    rewrite_cluster = sum(
        1 for p in recent_pm if p.get("category") in ("regime_shift", "logic_bug")
    )

    trigger_reasons: list[str] = []
    warning_reasons: list[str] = []
    conv_n = max(min_sample, CONVERGENCE_SAMPLE)
    if min_sample <= metrics.n < conv_n:
        # Phase 1 (Fast Falsification, N=15..34): alert only. Small-sample WR
        # and expectancy are too noisy to pause live or create candidates.
        if (
            metrics.expectancy_r < 0.0
            or metrics.profit_factor < 1.0
            or ladder["realized_wr"] < ladder["breakeven_wr"]
        ):
            warning_reasons.append(
                f"fast_falsification_warning(N={metrics.n}, E={metrics.expectancy_r:.3f}R, WR={ladder['realized_wr']:.1f}%<{ladder['breakeven_wr']:.1f}% BE)"
            )
    elif metrics.n >= conv_n:
        # Phase 2 (Active Sampling & Convergence, N>=35): raw degradation must
        # also clear a one-sided 95% confidence bound before taking action.
        raw_reasons: list[str] = []
        if (
            metrics.expectancy_r < TARGET_EXPECTANCY_R
            or metrics.profit_factor < MIN_PROFIT_FACTOR
        ):
            raw_reasons.append(
                f"r_gate_degraded(N={metrics.n}, E={metrics.expectancy_r:.3f}R, PF={metrics.profit_factor:.2f}, last50={metrics.last_50_expectancy_r:.3f}R)"
            )
        if ladder["target_wr"] > 0 and ladder["realized_wr"] < ladder["target_wr"]:
            raw_reasons.append(
                f"wr_below_target({ladder['realized_wr']:.1f}%<{ladder['target_wr']:.1f}%)"
            )
        if (
            ladder["target_rr"] > 0
            and ladder["realized_rr"] > 0
            and ladder["realized_rr"] < ladder["target_rr"] * 0.85
        ):
            raw_reasons.append(
                f"rr_below_target({ladder['realized_rr']:.2f}R<{ladder['target_rr']:.2f}R)"
            )
        if (
            metrics.max_drawdown_pct > REVIEW_DRAWDOWN_PCT
            or metrics.last_50_expectancy_r < 0
        ) and not raw_reasons:
            raw_reasons.append(
                f"drawdown_or_tail_degraded(DD={metrics.max_drawdown_pct:.1f}%, last50={metrics.last_50_expectancy_r:.3f}R)"
            )
        if raw_reasons:
            expectancy_conf = ladder["expectancy_upper_95"] < TARGET_EXPECTANCY_R
            wr_conf = (
                ladder["target_wr"] > 0
                and ladder["realized_wr"] < ladder["target_wr"]
                and ladder["wr_upper_95"] < ladder["target_wr"]
            )
            tail_conf = (
                metrics.last_50_expectancy_r < 0 and ladder["last50_upper_95"] < 0
            )
            if expectancy_conf or wr_conf or tail_conf:
                trigger_reasons.extend(raw_reasons)
            else:
                warning_reasons.extend(raw_reasons)
                warning_reasons.append(
                    f"confidence_interval_wide(E_upper95={ladder['expectancy_upper_95']:.3f}R, WR_upper95={ladder['wr_upper_95']:.1f}%, tail_upper95={ladder['last50_upper_95']:.3f}R)"
                )
    if rewrite_cluster >= 3:
        reason = f"postmortem_rewrite_cluster({rewrite_cluster}/10)"
        if metrics.n >= conv_n:
            trigger_reasons.append(reason)
        else:
            warning_reasons.append(reason)

    if not trigger_reasons:
        return {
            "pending": False,
            "reason": "early_warning" if warning_reasons else "healthy_or_collecting",
            "warning": bool(warning_reasons),
            "warning_reasons": warning_reasons,
            "live_workspace_id": live_id,
            "metrics": _safe_metrics_dict(metrics),
            "postmortem_counts": pm_counts,
            "sampling_ladder": ladder,
        }

    instrument = str(workspace.get("instrument") or "BTCUSD").upper()
    try:
        macro = client.macro_bias(instrument)
    except (OSError, ValueError, KeyError, RuntimeError):
        macro = {"instrument": instrument, "stale": True, "directional_bias": 0.0}

    try:
        snapshot = build_market_snapshot(
            client, workspace["symbol"], workspace["timeframe"], limit=200
        )
    except (OSError, ValueError, KeyError, RuntimeError):
        snapshot = {}

    try:
        lessons = HybridKnowledgeStore(client).search(
            query=f"{instrument} {workspace.get('strategy_family', '')} failure falsified",
            tickers=[instrument],
            card_types=["falsification_lesson"],
            limit=5,
            detail="summary",
        )["cards"]
    except (OSError, ValueError, KeyError, RuntimeError):
        lessons = []

    return {
        "pending": True,
        "warning": False,
        "warning_reasons": [],
        "live_workspace_id": live_id,
        "workspace_id": live_id,
        "slot_status": (_slot or {}).get("status", "live"),
        "trigger_reasons": trigger_reasons,
        "trials_so_far": sum(
            1 for c in cycles if int(c.get("live_workspace_id") or 0) == live_id
        ),
        "workspace": workspace,
        "metrics": _safe_metrics_dict(metrics),
        "sampling_ladder": ladder,
        "postmortem_counts": pm_counts,
        "macro_bias": macro,
        "market_snapshot": snapshot,
        "falsification_lessons": lessons,
    }


def propose_draft_via_gate(client, payload: dict) -> dict:
    """Enforce Evidence Contract, Risk-Audit PASS, 5-fixture validator, and WFO gate.

    Creates a draft workspace (never live!) ONLY when every code check passes.
    """
    family = str(payload.get("family") or "")
    params = payload.get("params") or {}
    hypothesis = str(payload.get("hypothesis") or "").strip()
    invalidation = str(payload.get("invalidation") or "").strip()
    counter_scenario = str(payload.get("counter_scenario") or "").strip()
    anchors = list(payload.get("evidence_anchors") or [])
    audit_verdict = str(payload.get("risk_audit_verdict") or "").upper()
    audit_notes = str(payload.get("risk_audit_notes") or "").strip()
    folds = int(payload.get("folds") or 4)
    min_oos_trades = int(payload.get("min_oos_trades") or 10)
    limit = min(int(payload.get("limit") or 30000), 60000)

    if family not in ALL_FAMILIES:
        raise ValueError(f"rsi: unknown strategy family {family!r}")
    if not isinstance(params, dict):
        raise TypeError("rsi: params must be an object")
    if not hypothesis or not invalidation:
        return {
            "promoted": False,
            "reasons": ["hypothesis and invalidation condition are mandatory"],
        }
    if not anchors:
        return {
            "promoted": False,
            "reasons": ["evidence_anchors required by Evidence Contract"],
        }
    if audit_verdict != "PASS":
        return {
            "promoted": False,
            "reasons": [
                f"independent risk_audit_verdict must be PASS (got {audit_verdict!r})"
            ],
        }

    # Stage 4a: 5-fixture synthetic sandbox validator
    candidate_strat = make_strategy(params, family)
    report = validate_strategy(candidate_strat)
    if not report.passed:
        return {
            "promoted": False,
            "validation": asdict(report),
            "reasons": ["synthetic_validation_failed", *report.errors],
        }

    slots = []
    slot_getter = getattr(client, "slots", None)
    if callable(slot_getter):
        try:
            slots = slot_getter()
        except (OSError, ValueError, KeyError, RuntimeError):
            slots = []
    target_workspace_id = int(payload.get("workspace_id") or 0)
    workspace = None
    slot_trades = None
    workspace_payload = payload.get("workspace")
    if target_workspace_id:
        for slot in slots:
            if int(slot.get("id") or 0) == target_workspace_id:
                workspace = slot.get("workspace") or slot
                slot_trades = list(slot.get("trades") or [])
                break
        if workspace is None:
            if isinstance(workspace_payload, dict) and payload.get("instrument"):
                workspace = dict(workspace_payload)
            else:
                raise ValueError(
                    f"rsi: workspace_id {target_workspace_id} is not an active slot"
                )
    elif isinstance(workspace_payload, dict) and (
        payload.get("instrument") or workspace_payload.get("instrument")
    ):
        workspace = dict(workspace_payload)
    elif payload.get("instrument"):
        workspace = {
            "instrument": payload.get("instrument"),
            "symbol": payload.get("symbol") or payload.get("instrument"),
            "timeframe": payload.get("timeframe") or "M15",
            "session_start_utc": payload.get("session_start_utc") or "00:00",
            "session_end_utc": payload.get("session_end_utc") or "23:59",
            "target_wr": payload.get("target_wr") or 60.0,
            "target_rr": payload.get("target_rr") or 2.0,
            "daily_dd_pct": payload.get("daily_dd_pct") or 3.0,
            "strategy_family": payload.get("strategy_family") or "mean-reversion",
            "params": payload.get("params") or {},
        }
    else:
        workspace = client.workspace()
        live_slot_id = int(client.state().get("live_workspace_id") or 0)
        for slot in slots:
            if int(slot.get("id") or 0) == live_slot_id:
                slot_trades = list(slot.get("trades") or [])
                break
    symbol = str(
        payload.get("symbol")
        or workspace.get("symbol")
        or workspace.get("instrument")
        or ""
    )
    timeframe = str(payload.get("timeframe") or workspace.get("timeframe") or "M15")
    instrument = str(
        payload.get("instrument") or workspace.get("instrument") or "BTCUSD"
    ).upper()
    workspace.setdefault("instrument", instrument)
    workspace.setdefault("symbol", symbol)
    workspace.setdefault("timeframe", timeframe)
    workspace.setdefault("session_start_utc", "00:00")
    workspace.setdefault("session_end_utc", "23:59")
    workspace.setdefault("target_wr", 60.0)
    workspace.setdefault("target_rr", 2.0)
    workspace.setdefault("daily_dd_pct", 3.0)
    workspace.setdefault("strategy_family", "mean-reversion")
    workspace.setdefault("params", {})
    live_id = int(workspace.get("id") or payload.get("workspace_id") or 0)

    research_getter = getattr(client, "research_bars", None)
    if callable(research_getter):
        rows = research_getter(symbol, timeframe, limit)
    else:
        rows = client.bars(symbol, timeframe, limit)
    if len(rows) < folds * 40:
        return {
            "promoted": False,
            "reasons": [f"insufficient bars ({len(rows)} < {folds * 40})"],
        }
    bars = [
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

    spread = 0.0
    tick_size = 0.0
    tick_value = 0.0
    swap_est = 0.0
    try:
        tick = client.price(symbol)
        spread = max(0.0, float(tick["ask"]) - float(tick["bid"]))
    except (OSError, ValueError, KeyError, RuntimeError):
        spread = 0.0
    try:
        sym_info = client.symbol(symbol)
        tick_size = float(sym_info.get("tick_size") or 0.0)
        tick_value = float(sym_info.get("tick_value") or 0.0)
        raw_swap = max(
            abs(float(sym_info.get("swap_long") or 0.0)),
            abs(float(sym_info.get("swap_short") or 0.0)),
        )
        if raw_swap > 0 and tick_value > 0:
            swap_est = round(0.25 * raw_swap * tick_value, 4)
    except (OSError, ValueError, KeyError, RuntimeError):
        pass
    costs = Costs(
        spread=spread,
        swap=swap_est,
        tick_size=tick_size,
        tick_value=tick_value,
    )

    cand_spec = parse_strategy_spec(params, family)
    macro_series = None
    if cand_spec.regime_filter.macro_bias_mode == "filter_opposing" and hasattr(
        client, "macro_history"
    ):
        try:
            snaps = client.macro_history(instrument, limit=1000)
            if snaps:
                macro_series = align_macro_to_bars(bars, snaps)
        except (OSError, ValueError, KeyError, RuntimeError):
            macro_series = None

    sess_start = str(workspace.get("session_start_utc") or "")
    sess_end = str(workspace.get("session_end_utc") or "")

    # Stage 4b: Walk-Forward + live parity + multiple-testing hurdle
    cand_wfo = walk_forward(
        bars,
        lambda: make_strategy(params, family),
        costs,
        family=family,
        params=params,
        folds=folds,
        session_start_utc=sess_start,
        session_end_utc=sess_end,
        macro_bias_series=macro_series,
        macro_bias_mode=cand_spec.regime_filter.macro_bias_mode,
        macro_bias_threshold=cand_spec.regime_filter.macro_bias_threshold,
    )
    live_family = workspace.get("strategy_family") or "donchian-breakout"
    live_params = workspace.get("params") or {}
    live_wfo = walk_forward(
        bars,
        lambda: make_strategy(live_params, live_family),
        costs,
        family=live_family,
        params=live_params,
        folds=folds,
        session_start_utc=sess_start,
        session_end_utc=sess_end,
    )

    try:
        cycles = client.rsi_cycles()
    except (OSError, ValueError, KeyError, RuntimeError):
        cycles = []
    dataset_trials = sum(
        1
        for c in cycles
        if str(c.get("instrument") or "").upper() == instrument
        and str(c.get("timeframe") or "") == timeframe
    )
    if dataset_trials == 0:
        dataset_trials = sum(
            1 for c in cycles if int(c.get("live_workspace_id") or 0) == live_id
        )
    n_trials = max(1, int(payload.get("n_trials") or 0) or (dataset_trials + 1))
    cand_config_hash = str(getattr(cand_wfo, "config_hash", "") or "")

    passed, reasons = evaluate_wfo_gate(
        cand_wfo,
        live=live_wfo,
        n_trials=n_trials,
        min_oos_trades=min_oos_trades,
    )

    if slot_trades is not None:
        trades = slot_trades
    else:
        trades = list(reversed(_live_trades(client, 500)))
    rs = [float(t.get("r_multiple") or 0.0) for t in trades]
    live_wr = 100.0 * sum(1 for r in rs if r > 0) / len(rs) if rs else 0.0
    settings_getter = getattr(client, "settings", None)
    try:
        live_settings = settings_getter() if callable(settings_getter) else {}
    except (OSError, ValueError, KeyError, RuntimeError):
        live_settings = {}
    daily_ceiling = float(live_settings.get("daily_dd_pct") or 3.0)
    want_daily = float(workspace.get("daily_dd_pct") or daily_ceiling)
    draft_cfg = {
        "instrument": workspace["instrument"],
        "broker_symbol": symbol,
        "timeframe": timeframe,
        "session_start_utc": workspace["session_start_utc"],
        "session_end_utc": workspace["session_end_utc"],
        "target_wr": float(payload.get("target_wr") or workspace["target_wr"]),
        "target_rr": float(payload.get("target_rr") or workspace["target_rr"]),
        "daily_dd_pct": min(want_daily, daily_ceiling),
        "strategy_family": family,
        "params": params,
    }

    if not passed:
        # Record rejected/falsified RSI cycles so dashboard observability and
        # multiple-testing n_trials remain accurate even when WFO rejects.
        try:
            client.record_rsi_cycle(
                {
                    "live_workspace_id": live_id,
                    "win_rate": round(live_wr, 2),
                    "target_wr": float(workspace["target_wr"]),
                    "sample_size": len(rs),
                    "candidate_config": draft_cfg,
                    "instrument": instrument,
                    "timeframe": timeframe,
                    "config_hash": cand_config_hash,
                    "outcome": "rejected",
                    "evidence": {
                        "outcome": "rejected",
                        "reasons": reasons,
                        "hypothesis": hypothesis,
                        "invalidation": invalidation,
                        "risk_audit_notes": audit_notes,
                        "anchors": anchors,
                        "n_trials": n_trials,
                        "candidate_wfo": asdict(cand_wfo),
                        "live_wfo": asdict(live_wfo),
                    },
                    "created_workspace_id": None,
                }
            )
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            print(f"rsi: failed to record rejected cycle ({exc})", flush=True)
        return {
            "promoted": False,
            "validation": asdict(report),
            "candidate_wfo": asdict(cand_wfo),
            "live_wfo": asdict(live_wfo),
            "n_trials": n_trials,
            "reasons": reasons,
        }

    # Stage 6: Create immutable draft workspace (human activates when flat!)
    name = str(payload.get("name") or f"RSI {family} {symbol} {timeframe}")
    created = client.create_workspace(name, draft_cfg, created_by="rsi-agent")
    new_ws_id = int(created.get("id") or 0)

    # Record promoted RSI cycle & notify human via optional webhook
    cycle_error = ""
    try:
        client.record_rsi_cycle(
            {
                "live_workspace_id": live_id,
                "win_rate": round(live_wr, 2),
                "target_wr": float(workspace["target_wr"]),
                "sample_size": len(rs),
                "candidate_config": draft_cfg,
                "instrument": instrument,
                "timeframe": timeframe,
                "config_hash": cand_config_hash,
                "outcome": "promoted",
                "evidence": {
                    "outcome": "promoted",
                    "hypothesis": hypothesis,
                    "invalidation": invalidation,
                    "risk_audit_notes": audit_notes,
                    "anchors": anchors,
                    "n_trials": n_trials,
                    "candidate_wfo": asdict(cand_wfo),
                    "live_wfo": asdict(live_wfo),
                },
                "created_workspace_id": new_ws_id,
            }
        )
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        cycle_error = str(exc)
        print(f"rsi: failed to record rsi cycle ({exc})", flush=True)

    if hasattr(client, "enqueue_notification"):
        try:
            client.enqueue_notification(
                "rsi_draft",
                f"[RSI DRAFT] New draft #{new_ws_id} — {name}\n"
                f"WFO OOS: {cand_wfo.oos_expectancy_r:+.3f}R | PF {cand_wfo.oos_profit_factor:.2f} | WR {cand_wfo.oos_win_rate:.1f}%\n"
                "The draft now runs a 60-day shadow forward test; PASS auto-migrates it live.",
                workspace_id=new_ws_id,
            )
        except (OSError, ValueError, KeyError, RuntimeError):
            pass

    now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    card_id = make_card_id("hyp", f"{new_ws_id}:{cand_wfo.config_hash}")
    try:
        HybridKnowledgeStore(client).ingest(
            KnowledgeCard(
                card_id=card_id,
                card_type="strategy_hypothesis",
                title=f"Draft #{new_ws_id}: {name}",
                summary=hypothesis,
                source_grade="A",
                verdict="supported",
                tickers=[instrument],
                tags=["strategy/hypothesis", f"family/{family}"],
                core_claims=[
                    hypothesis,
                    f"WFO OOS E={cand_wfo.oos_expectancy_r:.3f}R (live={live_wfo.oos_expectancy_r:.3f}R) across {cand_wfo.positive_folds}/{len(cand_wfo.folds)} folds",
                ],
                fact_check={
                    "verified": [
                        f"5-fixture synthetic validation passed ({report.elapsed_ms}ms)",
                        f"WFO data_hash={cand_wfo.data_hash} config_hash={cand_wfo.config_hash}",
                        f"Independent risk-auditor verdict: PASS ({audit_notes})",
                    ],
                    "discrepancies": [],
                    "unverifiable": [],
                },
                takeaways=[f"Invalidation: {invalidation}"],
                boundaries=[
                    counter_scenario
                    or "Pending human activation and live R-sample verification."
                ],
                related_ids=[str(a) for a in anchors if str(a).startswith("kc_")],
                published_at=now_iso,
            )
        )
    except (OSError, ValueError, KeyError, RuntimeError):
        pass

    return {
        "promoted": True,
        "draft_workspace_id": new_ws_id,
        "hypothesis_card_id": card_id,
        "candidate_wfo": asdict(cand_wfo),
        "live_wfo": asdict(live_wfo),
        "n_trials": n_trials,
        "cycle_error": cycle_error,
    }
