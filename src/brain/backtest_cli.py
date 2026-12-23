"""Backtest CLI: runs the reference strategy over an exported MT5 bar file.

Usage: python backtest_cli.py <bars.json> [--spread X] [--commission X]
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys

from engine import Bar, Costs, run
from strategy import DonchianBreakout


def t_stat(rs: list[float]) -> float:
    if len(rs) < 2:
        return 0.0
    sd = statistics.pstdev(rs)
    if not math.isfinite(sd) or sd <= 0.0:
        return 0.0
    return statistics.mean(rs) / (sd / len(rs) ** 0.5)


def load(path: str) -> list[Bar]:
    with open(path) as fh:
        rows = json.load(fh)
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


def report(label: str, result) -> None:
    print(
        f"{label}: trades={len(result.trades)} win_rate={result.win_rate:.1f}% "
        f"expectancy={result.expectancy_r:.3f}R pf={result.profit_factor:.2f} "
        f"max_dd={result.max_drawdown_pct:.2f}%"
    )


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("bars")
    parser.add_argument("--spread", type=float, default=0.9)
    parser.add_argument("--commission", type=float, default=0.0)
    parser.add_argument("--split", type=float, default=0.7)
    parser.add_argument("--max-trades-per-day", type=int, default=0)
    args = parser.parse_args(argv)

    bars = load(args.bars)
    if len(bars) < 200:
        print("not enough bars", file=sys.stderr)
        return 1
    if (
        not math.isfinite(args.split)
        or not 0.0 < args.split < 1.0
        or not math.isfinite(args.spread)
        or args.spread < 0
        or not math.isfinite(args.commission)
        or args.commission < 0
    ):
        print("invalid spread/commission/split arguments", file=sys.stderr)
        return 1

    costs = Costs(spread=args.spread, commission=args.commission, lot=1.0)
    strategy = DonchianBreakout()

    cut = int(len(bars) * args.split)
    if cut < 3 or len(bars) - cut < 3:
        print(
            f"split={cut} leaves fewer than 3 bars on one side (bars={len(bars)})",
            file=sys.stderr,
        )
        return 1
    cap = args.max_trades_per_day
    full = run(bars, strategy, costs, max_trades_per_day=cap)
    in_sample = run(bars[:cut], strategy, costs, max_trades_per_day=cap)
    out_sample = run(bars[cut:], strategy, costs, max_trades_per_day=cap)

    print(f"bars={len(bars)} split={cut} spread={args.spread}")
    report("full      ", full)
    report("in-sample ", in_sample)
    report("out-sample", out_sample)

    if full.trades:
        rs = [t.r_multiple for t in full.trades]
        sd = statistics.pstdev(rs) if len(rs) > 1 else 0.0
        print(f"r_mean={statistics.mean(rs):.3f} r_sd={sd:.3f} t_stat={t_stat(rs):.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
