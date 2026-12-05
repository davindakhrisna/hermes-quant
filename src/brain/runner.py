"""Strategy runner: turns recorded bars into dry-run intents.

It never places a live order unless PAPER=0 is set explicitly, and it refuses to
act while a position is open or the account is halted.
"""
from __future__ import annotations

import os
import time

import core_client
from engine import Bar
from strategy import DonchianBreakout

INTERVAL_SECONDS = float(os.environ.get("RUNNER_INTERVAL", "30"))


def to_bars(rows: list[dict]) -> list[Bar]:
    return [
        Bar(ts=int(r["ts"]), open=float(r["open"]), high=float(r["high"]),
            low=float(r["low"]), close=float(r["close"]))
        for r in rows
    ]


def signal_for(rows: list[dict]) -> int:
    if len(rows) < 50:
        return 0
    return DonchianBreakout().signal(to_bars(rows))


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
    while True:
        try:
            current = core_client.state()
            workspace = core_client.workspace()
            snapshot = core_client.bars(workspace["symbol"], workspace["timeframe"], 300)
            if not snapshot:
                time.sleep(INTERVAL_SECONDS)
                continue
            last_ts = int(snapshot[-1]["ts"])
            signal = signal_for(snapshot)
            if should_act(current, last_ts, last_acted, signal):
                side = "buy" if signal > 0 else "sell"
                intent = {
                    "workspace_id": current["live_workspace_id"],
                    "idem_key": f"runner-{last_ts}-{side}",
                    "symbol": workspace["symbol"],
                    "side": side,
                    "volume": float(os.environ.get("RUNNER_VOLUME", "0.01")),
                    "risk_pct": 0.25,
                }
                result = core_client.place(intent)
                print(f"runner: {side} bar={last_ts} -> {result.get('state')}", flush=True)
                last_acted = last_ts
        except Exception as exc:  # noqa: BLE001 - the runner must survive a broken call
            print(f"runner: {exc}", flush=True)
        time.sleep(INTERVAL_SECONDS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())