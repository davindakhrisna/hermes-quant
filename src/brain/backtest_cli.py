"""Backtest CLI: runs the reference strategy over an exported MT5 bar file.

Usage: python backtest_cli.py <bars.json> [--spread X] [--commission X]
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys

from engine import Bar, Costs, run
from strategy import DonchianBreakout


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

    costs = Costs(spread=args.spread, commission=args.commission, lot=1.0)
    strategy = DonchianBreakout()

    cut = int(len(bars) * args.split)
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
        print(
            f"r_mean={statistics.mean(rs):.3f} r_sd={statistics.pstdev(rs):.3f} "
            f"t_stat={statistics.mean(rs) / (statistics.pstdev(rs) / len(rs) ** 0.5):.2f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
