"""Brain service: liveness plus an on-demand backtest surface for the agent.

The backtest reads recorded bars from the control plane, applies the requested
strategy family with the live spread, and returns sample metrics. It never
writes orders or workspaces.
"""

import json
import math
import os
import signal
import sys
import threading
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import core_client
import forward
import news_service
import optimizer
import runner
import simulation
from backtest.wfo import evaluate_wfo_gate, first_oos_index, walk_forward
from engine import Bar, Costs, run
from knowledge import HybridKnowledgeStore, KnowledgeCard, make_card_id
from macro.bias import macro_series_for_bars
from rsi import build_market_snapshot, evaluate_rsi_trigger, propose_draft_via_gate
from strategies.families import ALL_FAMILIES
from strategies.spec import parse_strategy_spec
from strategies.validator import validate_strategy
from strategy import make_strategy

VERSION = "0.4.0"
FAMILIES = ALL_FAMILIES


def _bounded_int(
    payload: dict, key: str, default: int, minimum: int, maximum: int
) -> int:
    raw = payload.get(key)
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise TypeError(f"{key} must be an integer")
    try:
        value = float(raw)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"{key} must be finite") from exc
    if (
        not math.isfinite(value)
        or value != math.trunc(value)
        or value < minimum
        or value > maximum
    ):
        raise ValueError(f"{key} must be an integer {minimum}..{maximum}")
    return int(value)


def summarize(result) -> dict:
    ratio = result.profit_factor
    return {
        "n": len(result.trades),
        "expectancy_r": round(result.expectancy_r, 4),
        "profit_factor": 999.0 if not math.isfinite(ratio) else round(ratio, 3),
        "win_rate": round(result.win_rate, 1),
        "max_drawdown_pct": round(result.max_drawdown_pct, 2),
        "max_drawdown_r": round(result.max_drawdown_r, 2),
    }


def backtest(payload: dict) -> dict:
    symbol = str(payload.get("symbol") or "")
    timeframe = str(payload.get("timeframe") or "M15")
    family = str(payload.get("family") or "donchian-breakout")
    params = payload.get("params") or {}
    limit = min(_bounded_int(payload, "limit", 1000, 1, 1_000_000), 3000)
    if not symbol:
        raise ValueError("symbol is required")
    if family not in FAMILIES:
        raise ValueError(f"unknown family {family!r}")
    if not isinstance(params, dict):
        raise TypeError("params must be an object")
    rows = core_client.research_bars(symbol, timeframe, limit)
    if len(rows) < 50:
        raise ValueError(f"only {len(rows)} bars recorded")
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
    try:
        tick = core_client.price(symbol)
        bid = float(tick["bid"])
        ask = float(tick["ask"])
        if (
            not math.isfinite(bid)
            or not math.isfinite(ask)
            or bid <= 0
            or ask <= 0
            or ask < bid
        ):
            raise ValueError("invalid quote")
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        OverflowError,
    ) as exc:
        raise RuntimeError(f"price unavailable for backtest: {exc}") from exc
    spread = ask - bid
    costs = Costs(spread=spread)
    spec = parse_strategy_spec(params, family)
    cap = spec.max_trades_per_day
    result = run(
        bars,
        make_strategy(params, family),
        costs,
        session_start_utc=str(payload.get("session_start_utc") or ""),
        session_end_utc=str(payload.get("session_end_utc") or ""),
        max_trades_per_day=cap,
    )
    split = max(3, min(max(50, int(len(bars) * 0.7)), len(bars) - 3))
    train = run(
        bars[:split],
        make_strategy(params, family),
        costs,
        session_start_utc=str(payload.get("session_start_utc") or ""),
        session_end_utc=str(payload.get("session_end_utc") or ""),
        max_trades_per_day=cap,
    )
    test = run(
        bars[split:],
        make_strategy(params, family),
        costs,
        session_start_utc=str(payload.get("session_start_utc") or ""),
        session_end_utc=str(payload.get("session_end_utc") or ""),
        max_trades_per_day=cap,
    )
    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "family": family,
        "params": params,
        "bars": len(bars),
        "spread": round(costs.spread, 6),
        "metrics": summarize(result),
        "in_sample": summarize(train),
        "out_of_sample": summarize(test),
    }


def backtest_wfo(payload: dict) -> dict:
    """Validate on 5 synthetic fixtures, then run Walk-Forward OOS evaluation."""
    symbol = str(payload.get("symbol") or "")
    timeframe = str(payload.get("timeframe") or "M15")
    family = str(payload.get("family") or "donchian-breakout")
    params = payload.get("params") or {}
    folds = _bounded_int(payload, "folds", 4, 2, 20)
    n_trials = _bounded_int(payload, "n_trials", 1, 1, 100_000)
    limit = min(_bounded_int(payload, "limit", 1500, 1, 1_000_000), 3000)
    if not symbol:
        raise ValueError("symbol is required")
    if family not in FAMILIES:
        raise ValueError(f"unknown family {family!r}")
    if not isinstance(params, dict):
        raise TypeError("params must be an object")

    report = validate_strategy(make_strategy(params, family))
    if not report.passed:
        return {
            "symbol": symbol,
            "timeframe": timeframe,
            "family": family,
            "params": params,
            "validation": asdict(report),
            "gate_passed": False,
            "gate_reasons": ["synthetic_validation_failed", *report.errors],
        }

    rows = core_client.research_bars(symbol, timeframe, limit)
    if len(rows) < folds * 40:
        raise ValueError(f"only {len(rows)} bars recorded (need >= {folds * 40})")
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

    def failure(reason: str) -> dict:
        return {
            "symbol": symbol,
            "timeframe": timeframe,
            "family": family,
            "params": params,
            "bars": len(bars),
            "validation": asdict(report),
            "gate_passed": False,
            "gate_reasons": [reason],
        }

    try:
        costs = simulation.live_costs(core_client, symbol)
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        return failure(f"costs_unavailable_for_wfo: {exc}")
    try:
        settings = core_client.settings()
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        return failure(f"settings_unavailable_for_wfo: {exc}")
    if not isinstance(settings, dict):
        return failure("settings_unavailable_for_wfo")
    try:
        profile = simulation.profile_from_settings(settings)
    except (TypeError, ValueError, OverflowError) as exc:
        return failure(f"guardrails_unavailable_for_wfo: {exc}")
    risk_pct = simulation.effective_risk_pct({"params": params}, profile)
    if risk_pct <= 0:
        return failure("risk_budget_unavailable_for_wfo")
    first_ts = int(bars[0].ts)
    last_ts = int(bars[-1].ts)
    coverage_getter = getattr(core_client, "news_coverage", None)
    if not callable(coverage_getter):
        return failure("news_coverage_unavailable_for_wfo")
    try:
        covered = bool(coverage_getter(first_ts, last_ts))
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        return failure(f"news_coverage_unavailable_for_wfo: {exc}")
    if not covered:
        return failure("news_calendar_coverage_missing")
    events_getter = getattr(core_client, "news_events", None)
    if not callable(events_getter):
        return failure("news_events_unavailable_for_wfo")
    try:
        events = events_getter(max(0, first_ts - 7200), last_ts + 7200)
        news_windows = simulation.news_blackout_windows(events, bars)
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        return failure(f"news_events_unavailable_for_wfo: {exc}")

    spec = parse_strategy_spec(params, family)
    macro_series = None
    if spec.regime_filter.macro_bias_mode == "filter_opposing":
        inst = str(payload.get("instrument") or "").upper()
        if not inst:
            upper = symbol.upper()
            inst = (
                "BTCUSD" if "BTC" in upper else "XAUUSD" if "XAU" in upper else "USTEC"
            )
        history = getattr(core_client, "macro_history", None)
        if not callable(history):
            return failure("macro_history_unavailable_for_filter_opposing")
        try:
            snaps = history(inst, limit=1000)
        except (
            OSError,
            ValueError,
            KeyError,
            RuntimeError,
            TypeError,
            ArithmeticError,
        ) as exc:
            return failure(f"macro_history_unavailable_for_filter_opposing: {exc}")
        oos_at = min(first_oos_index(len(bars), folds), max(0, len(bars) - 1))
        macro_series, macro_error = macro_series_for_bars(
            bars,
            snaps,
            spec.regime_filter.macro_bias_mode,
            required_start_ts=int(bars[oos_at].ts) - 1,
        )
        if macro_error:
            return failure(macro_error)

    block_entry_fn, force_exit_fn = simulation.schedule_callbacks(profile)
    try:
        wfo = walk_forward(
            bars,
            lambda: make_strategy(params, family),
            costs,
            family=family,
            params=params,
            folds=folds,
            risk_pct=risk_pct,
            session_start_utc=str(payload.get("session_start_utc") or ""),
            session_end_utc=str(payload.get("session_end_utc") or ""),
            macro_bias_series=macro_series,
            macro_bias_mode=spec.regime_filter.macro_bias_mode,
            macro_bias_threshold=spec.regime_filter.macro_bias_threshold,
            guardrails=profile,
            news_windows=news_windows,
            block_entry_fn=block_entry_fn,
            force_exit_fn=force_exit_fn,
        )
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        ArithmeticError,
    ) as exc:
        return failure(f"wfo_failed: {exc}")
    passed, reasons = evaluate_wfo_gate(wfo, n_trials=n_trials)
    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "family": family,
        "params": params,
        "bars": len(bars),
        "spread": round(costs.spread, 6),
        "validation": asdict(report),
        "wfo": asdict(wfo),
        "gate_passed": passed,
        "gate_reasons": reasons,
    }


def rag_search(payload: dict) -> dict:
    store = HybridKnowledgeStore(core_client)
    return store.search(
        query=str(payload.get("query") or ""),
        tickers=payload.get("tickers"),
        card_types=payload.get("card_types"),
        published_after=payload.get("published_after"),
        limit=int(payload.get("limit") or 8),
        detail=str(payload.get("detail") or "summary"),
    )


def rag_ingest(payload: dict) -> dict:
    card_id = str(payload.get("card_id") or "")
    if not card_id:
        card_id = make_card_id(
            str(payload.get("card_type") or "card"),
            f"{payload.get('title', '')}:{payload.get('source_url', '')}:{payload.get('published_at', '')}",
        )
    card = KnowledgeCard(
        card_id=card_id,
        card_type=str(payload.get("card_type") or ""),
        title=str(payload.get("title") or ""),
        summary=str(payload.get("summary") or ""),
        source_grade=str(payload.get("source_grade") or ""),
        verdict=str(payload.get("verdict") or ""),
        tickers=list(payload.get("tickers") or []),
        tags=list(payload.get("tags") or []),
        source_url=str(payload.get("source_url") or ""),
        core_claims=list(payload.get("core_claims") or []),
        fact_check=dict(
            payload.get("fact_check")
            or {"verified": [], "discrepancies": [], "unverifiable": []}
        ),
        takeaways=list(payload.get("takeaways") or []),
        boundaries=list(payload.get("boundaries") or []),
        related_ids=list(payload.get("related_ids") or []),
        published_at=str(payload.get("published_at") or ""),
        expires_at=str(payload.get("expires_at") or ""),
    )
    return HybridKnowledgeStore(core_client).ingest(card)


def rag_retract(payload: dict) -> dict:
    card_id = str(payload.get("card_id") or "")
    reason = str(payload.get("reason") or "")
    if not card_id:
        raise ValueError("card_id is required")
    lesson_raw = payload.get("lesson_card")
    lesson: KnowledgeCard | None = None
    if isinstance(lesson_raw, dict):
        lesson = KnowledgeCard(
            card_id=str(
                lesson_raw.get("card_id")
                or make_card_id("lesson", f"{card_id}:{lesson_raw.get('title', '')}")
            ),
            card_type="falsification_lesson",
            title=str(lesson_raw.get("title") or f"Falsification lesson for {card_id}"),
            summary=str(lesson_raw.get("summary") or reason),
            source_grade=str(lesson_raw.get("source_grade") or "A"),
            verdict=str(lesson_raw.get("verdict") or "contradicted"),
            tickers=list(lesson_raw.get("tickers") or []),
            tags=list(lesson_raw.get("tags") or ["strategy/failure"]),
            core_claims=list(lesson_raw.get("core_claims") or []),
            takeaways=list(lesson_raw.get("takeaways") or []),
            boundaries=list(lesson_raw.get("boundaries") or []),
            published_at=str(lesson_raw.get("published_at") or ""),
        )
    return HybridKnowledgeStore(core_client).retract(
        card_id, reason, lesson_card=lesson
    )


class WorkerSupervisor:
    """Supervises background worker threads so /healthz fails loud if one exits."""

    def __init__(self, workers: list[tuple[str, object]]) -> None:
        self._specs = workers
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._threads: dict[str, threading.Thread] = {}
        self._heartbeats: dict[str, float] = {}
        self._errors: dict[str, str] = {}
        self._exited: dict[str, bool] = {}

    def start(self) -> None:
        for name, target in self._specs:
            with self._lock:
                self._exited[name] = False
                self._errors.pop(name, None)

            def _run(worker_name: str = name, fn=target) -> None:
                def _beat() -> None:
                    with self._lock:
                        self._heartbeats[worker_name] = time.time()

                completed = False
                try:
                    _beat()
                    rc = fn(stop_event=self._stop_event, on_heartbeat=_beat)
                    completed = True
                    if not self._stop_event.is_set():
                        with self._lock:
                            self._errors[worker_name] = (
                                f"exited unexpectedly (code={rc})"
                            )
                finally:
                    with self._lock:
                        self._exited[worker_name] = True
                        if not completed and not self._stop_event.is_set():
                            self._errors.setdefault(
                                worker_name, "crashed (see stderr traceback)"
                            )

            t = threading.Thread(target=_run, name=f"brain-{name}", daemon=True)
            self._threads[name] = t
            t.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        deadline = time.monotonic() + timeout
        for t in self._threads.values():
            remaining = max(0.0, deadline - time.monotonic())
            t.join(timeout=remaining)

    def health(self) -> tuple[bool, dict[str, dict]]:
        with self._lock:
            status: dict[str, dict] = {}
            all_ok = True
            for name, _ in self._specs:
                thread = self._threads.get(name)
                alive = bool(thread is not None and thread.is_alive())
                err = self._errors.get(name, "")
                exited = self._exited.get(name, False)
                ok = alive and not exited and not err
                if not ok:
                    all_ok = False
                entry: dict[str, object] = {
                    "alive": alive,
                    "last_heartbeat": self._heartbeats.get(name),
                }
                if err:
                    entry["error"] = err
                status[name] = entry
            return all_ok, status


class BrainHTTPServer(ThreadingHTTPServer):
    supervisor: WorkerSupervisor | None = None


class Handler(BaseHTTPRequestHandler):
    server_version = "hermes-quant-brain/" + VERSION

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        try:
            if parsed.path == "/healthz":
                sup = getattr(self.server, "supervisor", None)
                if sup is None:
                    self._json(
                        200, {"status": "ok", "service": "brain", "version": VERSION}
                    )
                else:
                    ok, workers = sup.health()
                    code = 200 if ok else 503
                    self._json(
                        code,
                        {
                            "status": "ok" if ok else "degraded",
                            "service": "brain",
                            "version": VERSION,
                            "workers": workers,
                        },
                    )
            elif parsed.path == "/macro/bias":
                inst = query.get("instrument", "BTCUSD")
                self._json(200, core_client.macro_bias(inst))
            elif parsed.path == "/rag/card":
                card_id = query.get("id", "")
                if not card_id:
                    self._json(400, {"error": "id is required"})
                    return
                self._json(200, core_client.knowledge_card(card_id))
            elif parsed.path == "/market/snapshot":
                symbol = query.get("symbol", "")
                if not symbol:
                    self._json(400, {"error": "symbol is required"})
                    return
                tf = query.get("timeframe", "M15")
                limit = int(query.get("limit", "200"))
                self._json(200, build_market_snapshot(core_client, symbol, tf, limit))
            elif parsed.path == "/rsi/pending":
                min_sample = int(query.get("min_sample", "15"))
                self._json(
                    200, evaluate_rsi_trigger(core_client, min_sample=min_sample)
                )
            else:
                self.send_error(404)
        except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
            self._json(400, {"error": str(exc)})
        except (OSError, RuntimeError) as exc:
            self._json(502, {"error": str(exc)})

    def do_POST(self) -> None:
        routes = {
            "/backtest": backtest,
            "/backtest/wfo": backtest_wfo,
            "/rag/search": rag_search,
            "/rag/ingest": rag_ingest,
            "/rag/retract": rag_retract,
            "/rsi/propose-draft": lambda p: propose_draft_via_gate(core_client, p),
        }
        handler = routes.get(self.path)
        if handler is None:
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
            self._json(200, handler(payload))
        except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
            self._json(400, {"error": str(exc)})
        except (OSError, RuntimeError) as exc:
            self._json(502, {"error": str(exc)})

    def log_message(self, *args: object) -> None:
        return


def _workers_enabled() -> bool:
    return os.environ.get("BRAIN_RUN_WORKERS", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def main() -> int:
    if not os.environ.get("CORE_URL"):
        print("brain: CORE_URL is required", file=sys.stderr)
        return 1
    port = int(os.environ.get("PORT", "8081"))
    server = BrainHTTPServer(("0.0.0.0", port), Handler)
    supervisor: WorkerSupervisor | None = None
    if _workers_enabled():
        supervisor = WorkerSupervisor(
            [
                ("runner", runner.main),
                ("news", news_service.main),
                ("forward", forward.main),
                ("optimizer", optimizer.main),
            ]
        )
        supervisor.start()
        server.supervisor = supervisor
        print("brain: runner, news, and forward workers started", flush=True)

    def _shutdown(_signum, _frame) -> None:
        if supervisor is not None:
            supervisor._stop_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, _shutdown)
        signal.signal(signal.SIGINT, _shutdown)

    print(f"brain listening on :{port}", flush=True)
    try:
        server.serve_forever()
    finally:
        if supervisor is not None:
            supervisor.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
