"""Deterministic parameter search that produces quarantined proposals.

No LLM is involved: the grid is fixed, costs come from the live spread, and a
candidate only leaves quarantine when a human promotes it. Promotion creates a
draft workspace; it never mutates the live configuration.
"""

from __future__ import annotations

import itertools
import math

from engine import Bar, Costs, run
from strategies.spec import parse_strategy_spec
from strategy import make_strategy

FAMILIES = ("donchian-breakout", "mean-reversion")
LOOKBACKS = (20, 30, 40)
PERIODS = (10, 20, 30)
Z_ENTRIES = (1.5, 2.0, 2.5)
STOPS = (1.0, 1.5, 2.0)
REWARDS = (1.5, 2.0, 2.5)
REWARDS_MR = (1.0, 1.5, 2.0)
EMA_PERIODS = (0, 100, 200)
SCALP_FAST = (5, 8)
SCALP_SLOW = (15, 21)
SPLIT = 0.7
MIN_BARS = 400
MIN_TEST_TRADES = 5
MIN_TEST_EXPECTANCY = 0.05


def to_bars(rows: list[dict]) -> list[Bar]:
    return [
        Bar(
            ts=int(r["ts"]),
            open=float(r["open"]),
            high=float(r["high"]),
            low=float(r["low"]),
            close=float(r["close"]),
        )
        for r in rows
    ]


def summarize(result) -> dict:
    ratio = result.profit_factor
    return {
        "n": len(result.trades),
        "expectancy_r": round(result.expectancy_r, 4),
        "profit_factor": 999.0 if not math.isfinite(ratio) else round(ratio, 3),
        "win_rate": round(result.win_rate, 1),
        "max_drawdown_pct": round(result.max_drawdown_pct, 2),
    }


def evaluate(bars: list[Bar], spread: float, family: str, params: dict) -> dict:
    split = max(100, int(len(bars) * SPLIT))
    strategy = make_strategy(params, family)
    spec = parse_strategy_spec(params, family)
    cap = spec.max_trades_per_day
    costs = Costs(spread=spread)
    return {
        "family": family,
        "params": params,
        "in_sample": summarize(
            run(bars[:split], strategy, costs, max_trades_per_day=cap)
        ),
        "out_of_sample": summarize(
            run(bars[split:], strategy, costs, max_trades_per_day=cap)
        ),
    }


def select(results: list[dict], limit: int = 3) -> list[dict]:
    """Best candidate per family first, then fill the remaining slots.

    Selecting purely by score produced three near-identical breakout variants,
    which hides whether a family has any edge at all.
    """
    eligible = [
        item
        for item in results
        if item["out_of_sample"]["n"] >= MIN_TEST_TRADES
        and item["out_of_sample"]["expectancy_r"] >= MIN_TEST_EXPECTANCY
    ]
    eligible.sort(key=lambda item: item["out_of_sample"]["expectancy_r"], reverse=True)

    def key(item):
        return tuple(sorted(item["params"].items()))

    chosen = []
    seen = set()
    for item in eligible:
        family = item["family"]
        if family in seen:
            continue
        chosen.append(item)
        seen.add(family)
        if len(chosen) >= limit:
            return chosen
    for item in eligible:
        if item in chosen:
            continue
        chosen.append(item)
        if len(chosen) >= limit:
            break
    return chosen[:limit]


def generate(client, limit: int = 3) -> int:
    workspace = client.workspace()
    bars = to_bars(client.bars(workspace["symbol"], workspace["timeframe"], 3000))
    if len(bars) < MIN_BARS:
        print(f"propose: {len(bars)} bars, need {MIN_BARS}", flush=True)
        return 0
    try:
        tick = client.price(workspace["symbol"])
        spread = max(0.0, float(tick["ask"]) - float(tick["bid"]))
    except Exception:  # noqa: BLE001 - a missing tick only zeroes the cost model
        spread = 0.0
    results = [
        evaluate(
            bars,
            spread,
            "donchian-breakout",
            {"lookback": lb, "stop_atr": st, "reward_ratio": rw, "ema_period": ema},
        )
        for lb, st, rw, ema in itertools.product(LOOKBACKS, STOPS, REWARDS, EMA_PERIODS)
    ]
    results += [
        evaluate(
            bars,
            spread,
            "mean-reversion",
            {"period": period, "z_entry": z, "stop_atr": st, "reward_ratio": rw},
        )
        for period, z, st, rw in itertools.product(
            PERIODS, Z_ENTRIES, STOPS, REWARDS_MR
        )
    ]
    if workspace["timeframe"] in ("M1", "M5"):
        results += [
            evaluate(
                bars,
                spread,
                "scalp-momentum",
                {"fast": fast, "slow": slow, "stop_atr": stop_atr, "reward_ratio": rw},
            )
            for fast, slow, stop_atr, rw in itertools.product(
                SCALP_FAST, SCALP_SLOW, (1.0, 1.5), (1.0, 1.5)
            )
            if fast < slow
        ]
    chosen = select(results, limit)
    created = 0
    for item in chosen:
        config = {
            "instrument": workspace["instrument"],
            "broker_symbol": workspace["symbol"],
            "timeframe": workspace["timeframe"],
            "session_start_utc": workspace["session_start_utc"],
            "session_end_utc": workspace["session_end_utc"],
            "target_wr": workspace["target_wr"],
            "target_rr": workspace["target_rr"],
            "daily_dd_pct": float(workspace.get("daily_dd_pct") or 0),
            "strategy_family": item["family"],
            "params": item["params"],
        }
        response = client.create_proposal(
            workspace["id"],
            config,
            {
                "in_sample": item["in_sample"],
                "out_of_sample": item["out_of_sample"],
                "spread": spread,
            },
        )
        if response.get("id"):
            created += 1
    print(
        f"propose: bars={len(bars)} selected={len(chosen)} created={created}",
        flush=True,
    )
    return created
