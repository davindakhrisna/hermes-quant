"""Walk-Forward Validation (WFO) & Multiple-Testing Hurdle for RSI promotion."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import simulation
from backtest.validation import (
    MIN_OBSERVATIONS,
    moment_shape,
    probabilistic_sharpe_ratio,
    sharpe_ratio,
)
from engine import Bar, Costs, Result, run
from strategies.spec import parse_strategy_spec


@dataclass(frozen=True)
class FoldMetrics:
    fold: int
    is_bars: int
    oos_bars: int
    oos_n: int
    oos_expectancy_r: float
    oos_profit_factor: float
    oos_max_dd_r: float
    oos_max_dd_pct: float


@dataclass(frozen=True)
class WFOResult:
    folds: list[FoldMetrics] = field(default_factory=list)
    total_oos_n: int = 0
    oos_expectancy_r: float = 0.0
    oos_profit_factor: float = 0.0
    oos_max_dd_r: float = 0.0
    oos_win_rate: float = 0.0
    oos_sharpe: float = 0.0
    oos_psr: float = 0.0
    positive_folds: int = 0
    positive_fold_ratio: float = 0.0
    data_hash: str = ""
    config_hash: str = ""
    failure_reason: str = ""


def bars_digest(bars: Sequence[Bar]) -> str:
    h = hashlib.sha256()
    for b in bars:
        h.update(
            f"{b.ts}:{b.open:.6f}:{b.high:.6f}:{b.low:.6f}:{b.close:.6f}:{b.volume}|".encode()
        )
    return h.hexdigest()[:16]


def config_digest(family: str, params: dict | None) -> str:
    canonical = json.dumps({"family": family, "params": params or {}}, sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


def multiple_testing_hurdle(base_expectancy_r: float, n_trials: int) -> float:
    """Increase required OOS expectancy logarithmically with cumulative trials tested."""
    trials = max(1, int(n_trials))
    return base_expectancy_r + 0.03 * math.log1p(trials - 1)


def sample_sharpe_stats(rs: Sequence[float]) -> tuple[float, float]:
    if len(rs) < 2:
        return 0.0, 0.0
    try:
        sharpe = sharpe_ratio(rs)
    except ValueError:
        return 0.0, 0.0
    if not math.isfinite(sharpe):
        return 0.0, 0.0
    psr = 0.0
    if len(rs) >= MIN_OBSERVATIONS:
        skew, kurtosis = moment_shape(rs)
        psr = probabilistic_sharpe_ratio(sharpe, len(rs), skew=skew, kurtosis=kurtosis)
    return round(sharpe, 4), round(psr, 4)


def _pf(rs: list[float]) -> float:
    wins = sum(r for r in rs if r > 0)
    losses = -sum(r for r in rs if r < 0)
    if losses == 0:
        return 999.0 if wins > 0 else 0.0
    return wins / losses


def _max_dd_r(rs: list[float]) -> float:
    cum = 0.0
    peak = 0.0
    worst = 0.0
    for r in rs:
        cum += r
        peak = max(peak, cum)
        worst = max(worst, peak - cum)
    return worst


def _max_dd_pct_from_rs(rs: list[float], risk_pct: float) -> float:
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in rs:
        equity = max(0.0, equity * (1.0 + r * (risk_pct / 100.0)))
        peak = max(peak, equity)
        if peak > 0:
            max_dd = max(max_dd, (peak - equity) / peak * 100.0)
    return max_dd


def wfo_oos_layout(
    total: int, folds: int, train_ratio: float = 0.65
) -> tuple[int, int]:
    if folds < 2:
        raise ValueError("wfo: folds must be >= 2")
    if total < folds * 40:
        raise ValueError(f"wfo: need at least {folds * 40} bars for {folds} folds")
    oos_total = max(folds * 20, int(total * (1.0 - train_ratio) * 1.4))
    oos_total = min(oos_total, total - 50)
    oos_slice = min(max(1, oos_total // folds), total // folds)
    return total - oos_slice * folds, oos_slice


def first_oos_index(total: int, folds: int, train_ratio: float = 0.65) -> int:
    return wfo_oos_layout(total, folds, train_ratio)[0]


def walk_forward(
    bars: Sequence[Bar],
    strategy_factory: Callable[[], object],
    costs: Costs,
    family: str = "",
    params: dict | None = None,
    folds: int = 4,
    train_ratio: float = 0.65,
    initial_equity: float = 10_000.0,
    risk_pct: float = 0.5,
    session_start_utc: str = "",
    session_end_utc: str = "",
    macro_bias_series: Sequence[dict | None] | None = None,
    macro_bias_mode: str = "off",
    macro_bias_threshold: float = 0.25,
    guardrails: dict | None = None,
    news_windows: Sequence[tuple[int, int]] = (),
    block_entry_fn: Callable[[int], bool] | None = None,
    force_exit_fn: Callable[[int], bool] | None = None,
    profile: dict | None = None,
) -> WFOResult:
    """Run rolling Walk-Forward OOS evaluation with strict causal folds."""
    if folds < 2:
        raise ValueError("wfo: folds must be >= 2")
    if guardrails is None and profile is not None:
        guardrails = profile
    if block_entry_fn is None or force_exit_fn is None:
        default_block, default_force = simulation.schedule_callbacks(guardrails or {})
        block_entry_fn = block_entry_fn or default_block
        force_exit_fn = force_exit_fn or default_force
    if len(bars) < folds * 40:
        raise ValueError(f"wfo: need at least {folds * 40} bars for {folds} folds")

    total = len(bars)
    # Partition the tail OOS region into `folds` equal contiguous OOS slices,
    # each preceded by a rolling training window.
    first_oos_start, oos_slice = wfo_oos_layout(total, folds, train_ratio)
    if macro_bias_mode == "filter_opposing":
        if macro_bias_series is None or len(macro_bias_series) < total:
            raise ValueError("wfo: macro_history_missing_for_filter_opposing")
        if not any(item is not None for item in macro_bias_series):
            raise ValueError("wfo: macro_history_missing_for_filter_opposing")
        if any(
            macro_bias_series[index] is None for index in range(first_oos_start, total)
        ):
            raise ValueError("wfo: macro_history_partial_for_filter_opposing")

    fold_rows: list[FoldMetrics] = []
    all_oos_rs: list[float] = []
    failure_reason = ""

    for f in range(folds):
        oos_start = first_oos_start + f * oos_slice
        oos_end = total if f == folds - 1 else oos_start + oos_slice
        # Include enough warmup context before oos_start for EMA-200 indicators,
        # then evaluate ONLY trades opened inside [oos_start, oos_end).
        warmup = min(oos_start, 250)
        window_bars = bars[oos_start - warmup : oos_end]
        window_macro = (
            macro_bias_series[oos_start - warmup : oos_end]
            if macro_bias_series is not None
            else None
        )
        oos_start_ts = bars[oos_start].ts

        res: Result = run(
            window_bars,
            strategy_factory(),
            costs,
            initial_equity=initial_equity,
            risk_pct=risk_pct,
            session_start_utc=session_start_utc,
            session_end_utc=session_end_utc,
            macro_bias_series=window_macro,
            macro_bias_mode=macro_bias_mode,
            macro_bias_threshold=macro_bias_threshold,
            max_trades_per_day=parse_strategy_spec(
                params or {}, family
            ).max_trades_per_day,
            guardrails=guardrails,
            news_windows=news_windows,
            block_entry_fn=block_entry_fn,
            force_exit_fn=force_exit_fn,
            trade_start_ts=oos_start_ts - 1,
        )
        if res.failure_reason and not failure_reason:
            failure_reason = f"fold {f + 1}: {res.failure_reason}"
        oos_trades = [t for t in res.trades if t.entry_ts >= oos_start_ts]
        rs = [t.r_multiple for t in oos_trades]
        all_oos_rs.extend(rs)

        exp_r = sum(rs) / len(rs) if rs else 0.0
        pf = _pf(rs)
        dd_r = _max_dd_r(rs)
        dd_pct = _max_dd_pct_from_rs(rs, risk_pct)
        fold_rows.append(
            FoldMetrics(
                fold=f + 1,
                is_bars=oos_start,
                oos_bars=oos_end - oos_start,
                oos_n=len(rs),
                oos_expectancy_r=round(exp_r, 4),
                oos_profit_factor=round(pf, 3),
                oos_max_dd_r=round(dd_r, 2),
                oos_max_dd_pct=round(dd_pct, 2),
            )
        )

    pos_folds = sum(
        1 for row in fold_rows if row.oos_n > 0 and row.oos_expectancy_r > 0
    )
    total_n = len(all_oos_rs)
    agg_exp = sum(all_oos_rs) / total_n if total_n else 0.0
    agg_wr = 100.0 * sum(1 for r in all_oos_rs if r > 0) / total_n if total_n else 0.0
    oos_sharpe, oos_psr = sample_sharpe_stats(all_oos_rs)
    return WFOResult(
        folds=fold_rows,
        total_oos_n=total_n,
        oos_expectancy_r=round(agg_exp, 4),
        oos_profit_factor=round(_pf(all_oos_rs), 3),
        oos_max_dd_r=round(_max_dd_r(all_oos_rs), 2),
        oos_win_rate=round(agg_wr, 1),
        oos_sharpe=oos_sharpe,
        oos_psr=oos_psr,
        positive_folds=pos_folds,
        positive_fold_ratio=round(pos_folds / folds, 3),
        data_hash=bars_digest(bars),
        config_hash=config_digest(family, params),
        failure_reason=failure_reason,
    )


def evaluate_wfo_gate(
    candidate: WFOResult,
    live: WFOResult | None = None,
    n_trials: int = 1,
    min_oos_trades: int = 10,
    min_positive_ratio: float = 0.60,
    base_min_expectancy_r: float = 0.08,
    min_improvement_r: float = 0.05,
    min_pf: float = 1.25,
    max_dd_r: float = 10.0,
    min_psr: float = 0.0,
) -> tuple[bool, list[str]]:
    """Deterministic Stage-4 promotion gate for candidate strategies."""
    reasons: list[str] = []
    if candidate.failure_reason:
        reasons.append(f"fold_failure: {candidate.failure_reason}")
    if candidate.total_oos_n < min_oos_trades:
        reasons.append(f"oos_n {candidate.total_oos_n} < {min_oos_trades}")
    if candidate.positive_fold_ratio < min_positive_ratio:
        reasons.append(
            f"positive_fold_ratio {candidate.positive_fold_ratio:.2f} < {min_positive_ratio:.2f}"
        )
    hurdle = multiple_testing_hurdle(base_min_expectancy_r, n_trials)
    if live is not None:
        hurdle = max(hurdle, live.oos_expectancy_r + min_improvement_r)
    if candidate.oos_expectancy_r < hurdle:
        reasons.append(
            f"oos_expectancy_r {candidate.oos_expectancy_r:.4f} < hurdle {hurdle:.4f} (trials={n_trials})"
        )
    if candidate.oos_profit_factor < min_pf:
        reasons.append(f"oos_pf {candidate.oos_profit_factor:.3f} < {min_pf:.2f}")
    if candidate.oos_max_dd_r > max_dd_r:
        reasons.append(f"oos_max_dd_r {candidate.oos_max_dd_r:.2f} > {max_dd_r:.2f}")
    if min_psr > 0.0 and candidate.oos_psr < min_psr:
        reasons.append(f"oos_psr {candidate.oos_psr:.3f} < {min_psr:.2f}")
    return len(reasons) == 0, reasons
