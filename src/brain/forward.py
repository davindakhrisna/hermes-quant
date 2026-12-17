"""Shadow forward-test worker for draft workspaces.

Every run uses bars recorded after the draft's creation timestamp for signals
and fills, while warmup indicators may read only bars closed before creation.
It never sends orders; results are posted to core, which recomputes the gate.
"""

from __future__ import annotations

import os
import threading
import time
from datetime import UTC, datetime

import core_client
from engine import Bar, Costs, run
from macro.bias import align_macro_to_bars
from strategies.spec import parse_strategy_spec
from strategy import make_strategy

INTERVAL_SECONDS = float(os.environ.get("FORWARD_TEST_INTERVAL", "30"))
BARS_LIMIT = 20000


def _parse_ts(raw: str) -> int:
    value = str(raw or "").strip()
    if not value:
        raise ValueError("forward test start_bar_ts is required")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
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
        trade_start_ts=start_ts,
    )
    risk_dollars = 10_000.0 * 0.5 / 100.0
    trades = []
    for trade in result.trades:
        if trade.entry_ts <= start_ts:
            continue
        trades.append(
            {
                "symbol": symbol,
                "side": "buy" if trade.side > 0 else "sell",
                "volume": 1.0,
                "open_price": round(trade.entry, 6),
                "close_price": round(trade.exit, 6),
                "pnl": round(trade.r_multiple * risk_dollars, 2),
                "r_multiple": round(trade.r_multiple, 6),
                "exit_reason": "forward",
                "opened_at": int(trade.entry_ts),
                "closed_at": int(trade.exit_ts),
            }
        )
    return {"trades": trades, "last_bar_ts": int(post_creation[-1].ts)}


def poll_once(client=None) -> int:
    core = client or core_client
    updated = 0
    tests = core.forward_tests()
    for test in tests:
        test_id = int(test.get("id") or 0)
        if test_id <= 0:
            continue
        try:
            payload = simulate_forward(test, core)
            if payload["last_bar_ts"] <= 0:
                continue
            stored_last = test.get("last_bar_ts")
            if stored_last:
                try:
                    if _parse_ts(str(stored_last)) == int(payload["last_bar_ts"]):
                        continue
                except ValueError:
                    pass
            result = core.record_forward_result(
                test_id, payload["trades"], payload["last_bar_ts"]
            )
            updated += 1
            if result.get("pass"):
                print(
                    f"forward: test #{test_id} PASSED "
                    f"({result.get('metrics', {}).get('n')} trades, "
                    f"E={result.get('metrics', {}).get('expectancy_r')}R)",
                    flush=True,
                )
            elif payload["trades"]:
                print(
                    f"forward: test #{test_id} running n={len(payload['trades'])}",
                    flush=True,
                )
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            print(f"forward: test #{test_id} skipped ({exc})", flush=True)
    return updated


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
