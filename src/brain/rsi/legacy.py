"""Recursive self improvement.

When the live workspace's win rate falls below its target, the loop stores the
recent outcomes in Qdrant, retrieves similar contexts, searches a small
parameter grid, and creates a promoted draft workspace with the best candidate.
No human approval is involved; a human only chooses which workspace is live.
"""

from __future__ import annotations

import time

import propose
import rag

MIN_SAMPLE = 30
TOP_K = 5


def win_rate(trades: list[dict]) -> float:
    if not trades:
        return 0.0
    wins = sum(1 for trade in trades if float(trade.get("r_multiple") or 0) > 0)
    return 100.0 * wins / len(trades)


def should_improve(rate: float, target: float, sample: int) -> bool:
    return sample >= MIN_SAMPLE and target > 0 and rate < target


def preferred_family(similar: list[dict]) -> str | None:
    winners = [row for row in similar if float(row.get("r") or 0) > 0]
    if not winners:
        return None
    counts: dict[str, int] = {}
    for row in winners:
        family = str(row.get("family") or "")
        if family:
            counts[family] = counts.get(family, 0) + 1
    if not counts:
        return None
    return max(counts, key=counts.get)


def candidates(bars: list, spread: float, family: str) -> list[dict]:
    results: list[dict] = []
    if family == "scalp-momentum":
        combos = [(3, 8, 1.0, 1.0), (5, 15, 1.0, 1.0), (5, 15, 1.5, 1.0)]
        for fast, slow, stop_atr, reward in combos:
            results.append(
                propose.evaluate(
                    bars,
                    spread,
                    family,
                    {
                        "fast": fast,
                        "slow": slow,
                        "stop_atr": stop_atr,
                        "reward_ratio": reward,
                    },
                )
            )
    elif family == "mean-reversion":
        for period in (10, 20):
            for z_entry in (1.5, 2.0):
                results.append(
                    propose.evaluate(
                        bars,
                        spread,
                        family,
                        {
                            "period": period,
                            "z_entry": z_entry,
                            "stop_atr": 1.0,
                            "reward_ratio": 1.0,
                        },
                    )
                )
    else:
        for lookback in (20, 30, 40):
            for ema in (0, 200):
                results.append(
                    propose.evaluate(
                        bars,
                        spread,
                        "donchian-breakout",
                        {
                            "lookback": lookback,
                            "stop_atr": 1.5,
                            "reward_ratio": 2.0,
                            "ema_period": ema,
                        },
                    )
                )
    return results


def sandbox(candidate: dict, current: dict) -> tuple[bool, dict]:
    """A candidate may only be promoted if its held-out sample is real and not
    worse than the live configuration on the same bars."""
    out = candidate["out_of_sample"]
    base = current["out_of_sample"]
    details = {
        "candidate_expectancy_r": out["expectancy_r"],
        "current_expectancy_r": base["expectancy_r"],
        "candidate_n": out["n"],
    }
    passed = out["n"] >= 5 and out["expectancy_r"] >= base["expectancy_r"]
    details["passed"] = passed
    return passed, details


def best_candidate(results: list[dict]) -> dict | None:
    """Prefer a candidate with a real out-of-sample sample; otherwise the least bad."""
    eligible = [row for row in results if row["out_of_sample"]["n"] >= 5]
    pool = eligible or results
    if not pool:
        return None
    pool.sort(key=lambda row: row["out_of_sample"]["expectancy_r"], reverse=True)
    return pool[0]


def run(client, rag_module=rag) -> int:
    workspace = client.workspace()
    try:
        trades = client.trades(200, scope="live")
    except TypeError:
        trades = client.trades(200)
    rate = win_rate(trades)
    if not should_improve(rate, float(workspace.get("target_wr") or 0), len(trades)):
        return 0

    evidence: dict = {"win_rate": round(rate, 2), "sample": len(trades)}
    similar: list[dict] = []
    try:
        rag_module.ensure_collection()
        for trade in trades[:20]:
            text = f"{trade.get('side')} {trade.get('symbol')} {trade.get('r_multiple')}R {trade.get('exit_reason')}"
            rag_module.upsert(
                f"trade-{trade.get('ticket')}",
                text,
                {
                    "r": float(trade.get("r_multiple") or 0),
                    "family": workspace.get("strategy_family", ""),
                    "ticket": str(trade.get("ticket", "")),
                },
            )
        similar = rag_module.search(
            f"{workspace['symbol']} loss {workspace.get('strategy_family', '')}", TOP_K
        )
    except Exception as exc:  # noqa: BLE001 - RAG must not block promotion
        evidence["rag_error"] = str(exc)
    evidence["similar"] = similar

    rows = client.bars(workspace["symbol"], workspace["timeframe"], 2000)
    bars = propose.to_bars(rows)
    if len(bars) < propose.MIN_BARS:
        evidence["skipped"] = f"only {len(bars)} bars"
        return 0
    try:
        tick = client.price(workspace["symbol"])
        spread = max(0.0, float(tick["ask"]) - float(tick["bid"]))
    except Exception:  # noqa: BLE001 - missing tick only zeroes the cost model
        spread = 0.0

    family = workspace.get("strategy_family") or "donchian-breakout"
    results = candidates(bars, spread, family)
    hint = preferred_family(similar)
    if hint:
        hinted = [row for row in results if row["family"] == hint]
        if hinted:
            results = hinted
    chosen = best_candidate(results)
    if chosen is None:
        evidence["skipped"] = "no candidate"
        return 0
    current = propose.evaluate(bars, spread, family, workspace.get("params") or {})
    passed, sandbox_details = sandbox(chosen, current)
    evidence["sandbox"] = sandbox_details
    if not passed:
        print(
            f"rsi: sandbox rejected candidate (oos {sandbox_details['candidate_expectancy_r']:.3f}R)",
            flush=True,
        )
        client.record_rsi_cycle(
            {
                "live_workspace_id": workspace["id"],
                "sample_size": len(trades),
                "win_rate": round(rate, 2),
                "target_wr": workspace["target_wr"],
                "evidence": evidence,
                "candidate_config": {
                    "strategy_family": chosen["family"],
                    "params": chosen["params"],
                },
                "instrument": str(workspace.get("instrument") or "").upper(),
                "timeframe": str(workspace.get("timeframe") or ""),
                "outcome": "rejected",
            }
        )
        return 0

    config = {
        "instrument": workspace["instrument"],
        "broker_symbol": workspace["symbol"],
        "timeframe": workspace["timeframe"],
        "session_start_utc": workspace["session_start_utc"],
        "session_end_utc": workspace["session_end_utc"],
        "target_wr": workspace["target_wr"],
        "target_rr": workspace["target_rr"],
        "daily_dd_pct": workspace.get("daily_dd_pct") or 20,
        "strategy_family": chosen["family"],
        "params": chosen["params"],
    }
    created = client.create_workspace(f"rsi-{int(time.time())}", config, "rsi-agent")
    client.record_rsi_cycle(
        {
            "live_workspace_id": workspace["id"],
            "sample_size": len(trades),
            "win_rate": round(rate, 2),
            "target_wr": workspace["target_wr"],
            "evidence": evidence,
            "candidate_config": config,
            "created_workspace_id": created.get("id"),
            "instrument": str(workspace.get("instrument") or "").upper(),
            "timeframe": str(workspace.get("timeframe") or ""),
            "outcome": "promoted",
        }
    )
    print(
        f"rsi: promoted workspace {created.get('id')} family={chosen['family']} rate={rate:.1f}%",
        flush=True,
    )
    return int(created.get("id") or 0)
