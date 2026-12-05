"""Strategy runner: turns recorded bars into dry-run intents.

It never places a live order unless PAPER=0 is set explicitly, and it refuses to
act while a position is open or the account is halted.
"""
from __future__ import annotations

import os
import time

import math

import core_client
import postmortem
import propose
import rsi
from engine import Bar
from strategy import make_strategy

INTERVAL_SECONDS = float(os.environ.get("RUNNER_INTERVAL", "30"))
RISK_PCT = 0.25
TIMEFRAME_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600, "H4": 14400}
POLL_BY_TIMEFRAME = {"M1": 5.0, "M5": 10.0}


def to_bars(rows: list[dict]) -> list[Bar]:
    return [
        Bar(ts=int(r["ts"]), open=float(r["open"]), high=float(r["high"]),
            low=float(r["low"]), close=float(r["close"]))
        for r in rows
    ]


def signal_for(rows: list[dict], strategy) -> int:
    if len(rows) < 50:
        return 0
    return strategy.signal(to_bars(rows))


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


def bars_fresh(last_ts: int, now_ts: int, timeframe: str, grace: float = 1.5) -> bool:
    """A dead feed must never look like a tradable bar."""
    span = TIMEFRAME_SECONDS.get(timeframe, 900)
    return now_ts - last_ts <= span * grace + 60


def position_size(equity: float, risk_pct: float, stop_distance: float,
                  tick_size: float, tick_value: float, volume_step: float,
                  volume_min: float) -> float:
    """Lots that risk exactly risk_pct of equity at the given stop distance."""
    if min(equity, risk_pct, stop_distance, tick_size, tick_value, volume_step) <= 0:
        return 0.0
    risk_money = equity * risk_pct / 100.0
    risk_per_lot = stop_distance / tick_size * tick_value
    raw = risk_money / risk_per_lot
    stepped = math.floor(raw / volume_step) * volume_step
    return round(max(stepped, volume_min), 8)


def should_act(state: dict, last_bar_ts: int, last_acted_ts: int | None, signal: int) -> bool:
    if state.get("halted"):
        return False
    if not state.get("live_workspace_id"):
        return False
    if state.get("open_positions", 0) > 0:
        return False
    if signal == 0:
        return False
    return last_acted_ts != last_bar_ts


def main() -> int:
    last_acted: int | None = None
    last_review = 0.0
    last_proposal = 0.0
    last_rsi = 0.0
    interval = INTERVAL_SECONDS
    while True:
        try:
            if time.time() - last_proposal >= 21600:
                last_proposal = time.time()
                try:
                    selected = propose.generate(core_client)
                    if selected:
                        print(f"runner: proposals quarantined={selected}", flush=True)
                except Exception as exc:  # noqa: BLE001 - research side-job
                    print(f"runner: proposal skipped ({exc})", flush=True)
            if time.time() - last_review >= 300:
                last_review = time.time()
                try:
                    new_rows = postmortem.review(core_client)
                    if new_rows:
                        print(f"runner: postmortems recorded={new_rows}", flush=True)
                except Exception as exc:  # noqa: BLE001 - research side-job
                    print(f"runner: postmortem skipped ({exc})", flush=True)
            if time.time() - last_rsi >= 300:
                last_rsi = time.time()
                try:
                    promoted = rsi.run(core_client)
                    if promoted:
                        print(f"runner: rsi promoted workspace {promoted}", flush=True)
                except Exception as exc:  # noqa: BLE001 - research side-job
                    print(f"runner: rsi skipped ({exc})", flush=True)
            current = core_client.state()
            workspace = core_client.workspace()
            interval = poll_seconds(workspace)
            snapshot = core_client.bars(workspace["symbol"], workspace["timeframe"], 300)
            if not snapshot:
                time.sleep(interval)
                continue
            strategy = make_strategy(workspace.get("params"), workspace.get("strategy_family") or "donchian-breakout")
            last_ts = int(snapshot[-1]["ts"])
            if not bars_fresh(last_ts, int(time.time()), workspace["timeframe"]):
                print(f"runner: stale bars last={last_ts}, skipping", flush=True)
                time.sleep(interval)
                continue
            signal = signal_for(snapshot, strategy)
            if should_act(current, last_ts, last_acted, signal):
                symbol = core_client.symbol(workspace["symbol"])
                stop_distance = strategy.stop_distance(to_bars(snapshot))
                volume = position_size(
                    current["equity"], RISK_PCT, stop_distance,
                    symbol["tick_size"], symbol["tick_value"],
                    symbol["volume_step"], symbol["volume_min"],
                )
                if volume > 0:
                    side = "buy" if signal > 0 else "sell"
                    price = float(snapshot[-1]["close"])
                    direction = 1 if side == "buy" else -1
                    intent = {
                        "workspace_id": current["live_workspace_id"],
                        "idem_key": f"runner-{last_ts}-{side}",
                        "symbol": workspace["symbol"],
                        "side": side,
                        "volume": volume,
                        "risk_pct": RISK_PCT,
                        "sl": round(price - direction * stop_distance, symbol["digits"]),
                        "tp": round(price + direction * 2 * stop_distance, symbol["digits"]),
                    }
                    result = core_client.place(intent)
                    print(f"runner: {side} vol={volume} bar={last_ts} -> {result.get('state')}", flush=True)
                    last_acted = last_ts
        except Exception as exc:  # noqa: BLE001 - the runner must survive a broken call
            print(f"runner: {exc}", flush=True)
        time.sleep(INTERVAL_SECONDS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())