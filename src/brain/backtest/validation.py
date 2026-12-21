"""Pure-stdlib statistical validation for R-multiple trade samples.

Sharpe ratios here are per-observation and never annualised because they are
paired with the sample count. Kurtosis is non-excess (3 for a Gaussian), the
convention the Bailey/Lopez de Prado formulas require.
"""

from __future__ import annotations

import math
import random
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import combinations

EULER_MASCHERONI = 0.5772156649015329
GAUSSIAN_KURTOSIS = 3.0
MIN_OBSERVATIONS = 30
DEFAULT_CSCV_SPLITS = 16

_NORMAL = statistics.NormalDist()


def _as_finite_list(returns: Sequence[float], name: str = "returns") -> list[float]:
    values = [float(value) for value in returns]
    if any(not math.isfinite(value) for value in values):
        raise ValueError(f"{name} must be finite")
    return values


def _require_finite(name: str, value: float) -> None:
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite, got {value}")


def sharpe_ratio(
    returns: Sequence[float], risk_free: float = 0.0, ddof: int = 1
) -> float:
    values = _as_finite_list(returns)
    if len(values) < 2:
        raise ValueError(
            f"sharpe_ratio needs at least 2 observations, got {len(values)}"
        )
    if ddof < 0 or ddof >= len(values):
        raise ValueError(
            f"sharpe_ratio ddof must be in [0, {len(values) - 1}), got {ddof}"
        )
    _require_finite("risk_free", risk_free)
    excess = [value - risk_free for value in values]
    mean = math.fsum(excess) / len(excess)
    variance = math.fsum((value - mean) ** 2 for value in excess) / (len(excess) - ddof)
    if variance <= 0.0:
        return float("nan")
    return mean / math.sqrt(variance)


def moment_shape(returns: Sequence[float]) -> tuple[float, float]:
    values = _as_finite_list(returns)
    if len(values) < 2:
        raise ValueError(
            f"moment_shape needs at least 2 observations, got {len(values)}"
        )
    mean = math.fsum(values) / len(values)
    second = math.fsum((value - mean) ** 2 for value in values) / len(values)
    if second <= 0.0:
        raise ValueError("moment_shape needs non-zero dispersion")
    skew = (math.fsum((value - mean) ** 3 for value in values) / len(values)) / (
        second**1.5
    )
    kurtosis = (math.fsum((value - mean) ** 4 for value in values) / len(values)) / (
        second**2
    )
    return skew, kurtosis


def probabilistic_sharpe_ratio(
    observed_sharpe: float,
    n_observations: int,
    benchmark_sharpe: float = 0.0,
    skew: float = 0.0,
    kurtosis: float = GAUSSIAN_KURTOSIS,
) -> float:
    for name, value in (
        ("observed_sharpe", observed_sharpe),
        ("n_observations", n_observations),
        ("benchmark_sharpe", benchmark_sharpe),
        ("skew", skew),
        ("kurtosis", kurtosis),
    ):
        _require_finite(name, value)
    if n_observations < MIN_OBSERVATIONS:
        raise ValueError(
            f"need at least {MIN_OBSERVATIONS} observations, got {n_observations}"
        )
    if kurtosis < 1.0:
        raise ValueError(
            "kurtosis must be the non-excess fourth moment (>= 1, 3 for a Gaussian), "
            f"got {kurtosis}"
        )
    variance_term = (
        1.0 - skew * observed_sharpe + (kurtosis - 1.0) / 4.0 * observed_sharpe**2
    )
    if variance_term <= 0.0:
        raise ValueError(
            f"the Sharpe variance term is {variance_term:.4f}, not positive; "
            "the supplied moments are inconsistent with this Sharpe"
        )
    statistic = (
        (observed_sharpe - benchmark_sharpe)
        * math.sqrt(n_observations - 1)
        / math.sqrt(variance_term)
    )
    return float(_NORMAL.cdf(statistic))


def expected_maximum_sharpe(n_trials: int, trial_sharpe_std: float) -> float:
    _require_finite("n_trials", n_trials)
    _require_finite("trial_sharpe_std", trial_sharpe_std)
    if n_trials < 1:
        raise ValueError(f"n_trials must be at least 1, got {n_trials}")
    if trial_sharpe_std < 0.0:
        raise ValueError(f"trial_sharpe_std must be >= 0, got {trial_sharpe_std}")
    if n_trials == 1 or trial_sharpe_std == 0.0:
        return 0.0
    quantile_a = _NORMAL.inv_cdf(1.0 - 1.0 / n_trials)
    quantile_b = _NORMAL.inv_cdf(1.0 - 1.0 / (n_trials * math.e))
    return float(
        trial_sharpe_std
        * ((1.0 - EULER_MASCHERONI) * quantile_a + EULER_MASCHERONI * quantile_b)
    )


@dataclass(frozen=True)
class DeflatedSharpeResult:
    observed_sharpe: float
    expected_maximum_sharpe: float
    deflated_sharpe_ratio: float
    n_trials: int
    n_observations: int
    trial_sharpe_std: float
    skew: float
    kurtosis: float
    survives: bool
    confidence: float


def deflated_sharpe_ratio(
    observed_sharpe: float,
    n_trials: int,
    n_observations: int,
    trial_sharpe_std: float,
    skew: float = 0.0,
    kurtosis: float = GAUSSIAN_KURTOSIS,
    confidence: float = 0.95,
) -> DeflatedSharpeResult:
    if not 0.0 < confidence < 1.0:
        raise ValueError(f"confidence must be in (0, 1), got {confidence}")
    bar = expected_maximum_sharpe(n_trials, trial_sharpe_std)
    dsr = probabilistic_sharpe_ratio(
        observed_sharpe=observed_sharpe,
        n_observations=n_observations,
        benchmark_sharpe=bar,
        skew=skew,
        kurtosis=kurtosis,
    )
    return DeflatedSharpeResult(
        observed_sharpe=observed_sharpe,
        expected_maximum_sharpe=bar,
        deflated_sharpe_ratio=dsr,
        n_trials=n_trials,
        n_observations=n_observations,
        trial_sharpe_std=trial_sharpe_std,
        skew=skew,
        kurtosis=kurtosis,
        survives=dsr > confidence,
        confidence=confidence,
    )


@dataclass(frozen=True)
class FDRResult:
    rejected: tuple[bool, ...]
    adjusted_p_values: tuple[float, ...]
    n_rejected: int
    threshold: float
    fdr: float


def benjamini_hochberg(p_values: Sequence[float], fdr: float = 0.05) -> FDRResult:
    if not 0.0 < fdr < 1.0:
        raise ValueError(f"fdr must be in (0, 1), got {fdr}")
    values = _as_finite_list(p_values, "p_values")
    if not values:
        raise ValueError("p_values is empty")
    if any(value < 0.0 or value > 1.0 for value in values):
        raise ValueError("every p-value must lie in [0, 1]")
    n = len(values)
    order = sorted(range(n), key=lambda index: values[index])
    sorted_p = [values[index] for index in order]
    cutoff_rank = 0
    for position, p_value in enumerate(sorted_p, start=1):
        if p_value <= (position / n) * fdr:
            cutoff_rank = position
    threshold = sorted_p[cutoff_rank - 1] if cutoff_rank > 0 else 0.0
    adjusted_sorted = [0.0] * n
    running = 1.0
    for position in range(n, 0, -1):
        candidate = n / position * sorted_p[position - 1]
        running = min(running, candidate)
        adjusted_sorted[position - 1] = min(max(running, 0.0), 1.0)
    rejected = [False] * n
    adjusted = [0.0] * n
    for position, original_index in enumerate(order):
        rejected[original_index] = position + 1 <= cutoff_rank
        adjusted[original_index] = adjusted_sorted[position]
    return FDRResult(
        rejected=tuple(rejected),
        adjusted_p_values=tuple(adjusted),
        n_rejected=cutoff_rank,
        threshold=threshold,
        fdr=fdr,
    )


@dataclass(frozen=True)
class CSCVResult:
    pbo: float
    logits: tuple[float, ...]
    n_splits: int
    n_strategies: int
    n_observations: int
    dropped_observations: int
    in_sample_sharpes: tuple[float, ...]
    out_of_sample_sharpes: tuple[float, ...]
    performance_degradation: float | None


def _column_sharpe(rows: Sequence[Sequence[float]], column: int, ddof: int) -> float:
    return sharpe_ratio([row[column] for row in rows], ddof=ddof)


def probability_of_backtest_overfitting(
    performance: Sequence[Sequence[float]],
    n_splits: int = DEFAULT_CSCV_SPLITS,
    ddof: int = 1,
) -> CSCVResult:
    if n_splits < 4 or n_splits % 2 != 0:
        raise ValueError(f"n_splits must be an even number >= 4, got {n_splits}")
    rows = [list(row) for row in performance]
    if not rows:
        raise ValueError("performance is empty")
    n_strategies = len(rows[0])
    if n_strategies < 2:
        raise ValueError(
            f"CSCV ranks strategies against each other and needs at least 2, got {n_strategies}"
        )
    for row in rows:
        if len(row) != n_strategies:
            raise ValueError("performance rows must have equal length")
        if any(not math.isfinite(float(value)) for value in row):
            raise ValueError("performance must be finite")
    matrix = [[float(value) for value in row] for row in rows]
    n_rows = len(matrix)
    subset_size = n_rows // n_splits
    if subset_size < 2:
        raise ValueError(
            f"{n_rows} rows split {n_splits} ways gives {subset_size} row(s) per subset; "
            "each subset needs at least 2 for a Sharpe"
        )
    used_rows = subset_size * n_splits
    dropped = n_rows - used_rows
    trimmed = matrix[:used_rows]
    subsets = [
        trimmed[index * subset_size : (index + 1) * subset_size]
        for index in range(n_splits)
    ]
    all_indices = set(range(n_splits))
    logits: list[float] = []
    in_sample_sharpes: list[float] = []
    out_sample_sharpes: list[float] = []

    for chosen in combinations(range(n_splits), n_splits // 2):
        rest = sorted(all_indices - set(chosen))
        in_sample = [row for index in chosen for row in subsets[index]]
        out_sample = [row for index in rest for row in subsets[index]]
        in_scores = [
            _column_sharpe(in_sample, column, ddof) for column in range(n_strategies)
        ]
        if not any(math.isfinite(score) for score in in_scores):
            continue
        best = max(
            (index for index, score in enumerate(in_scores) if math.isfinite(score)),
            key=lambda index: in_scores[index],
        )
        out_scores = [
            _column_sharpe(out_sample, column, ddof) for column in range(n_strategies)
        ]
        finite_out = [
            (index, score)
            for index, score in enumerate(out_scores)
            if math.isfinite(score)
        ]
        if not any(index == best for index, _ in finite_out) or len(finite_out) < 2:
            continue
        best_out = out_scores[best]
        values = [score for _, score in finite_out]
        less = sum(1 for score in values if score < best_out)
        equal = sum(1 for score in values if score == best_out)
        rank = less + (equal + 1) / 2.0
        omega = rank / (len(values) + 1)
        omega = min(max(omega, 1e-12), 1.0 - 1e-12)
        logits.append(math.log(omega / (1.0 - omega)))
        in_sample_sharpes.append(in_scores[best])
        out_sample_sharpes.append(best_out)

    if not logits:
        raise ValueError(
            "no split produced a usable Sharpe; every strategy may have zero variance "
            "within the subsets"
        )
    mean_in = math.fsum(in_sample_sharpes) / len(in_sample_sharpes)
    denominator = math.fsum((value - mean_in) ** 2 for value in in_sample_sharpes)
    degradation: float | None = None
    if len(in_sample_sharpes) >= 2 and denominator > 0.0:
        mean_out = math.fsum(out_sample_sharpes) / len(out_sample_sharpes)
        numerator = math.fsum(
            (in_value - mean_in) * (out_value - mean_out)
            for in_value, out_value in zip(in_sample_sharpes, out_sample_sharpes)
        )
        degradation = numerator / denominator
    return CSCVResult(
        pbo=sum(1 for logit in logits if logit <= 0.0) / len(logits),
        logits=tuple(logits),
        n_splits=len(logits),
        n_strategies=n_strategies,
        n_observations=used_rows,
        dropped_observations=dropped,
        in_sample_sharpes=tuple(in_sample_sharpes),
        out_of_sample_sharpes=tuple(out_sample_sharpes),
        performance_degradation=degradation,
    )


def _percentile_sorted(values: list[float], quantile: float) -> float:
    if len(values) == 1:
        return values[0]
    position = (len(values) - 1) * quantile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return values[lower]
    weight = position - lower
    return values[lower] * (1.0 - weight) + values[upper] * weight


def bootstrap_sharpe_ci(
    returns: Sequence[float],
    n_bootstrap: int = 1000,
    confidence: float = 0.95,
    seed: int = 42,
) -> dict:
    values = _as_finite_list(returns)
    if len(values) < 5:
        raise ValueError("bootstrap_sharpe_ci needs at least 5 observations")
    if (
        isinstance(n_bootstrap, bool)
        or not isinstance(n_bootstrap, int)
        or n_bootstrap < 1
    ):
        raise ValueError(f"n_bootstrap must be an integer >= 1, got {n_bootstrap}")
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise ValueError(f"seed must be an integer >= 0, got {seed}")
    if not 0.0 < confidence < 1.0:
        raise ValueError(f"confidence must be in (0, 1), got {confidence}")
    observed = sharpe_ratio(values)
    if not math.isfinite(observed):
        raise ValueError("bootstrap_sharpe_ci needs non-zero dispersion")
    rng = random.Random(seed)
    sharpes: list[float] = []
    for _ in range(n_bootstrap):
        sample = [values[rng.randrange(len(values))] for _ in values]
        sharpes.append(sharpe_ratio(sample))
    sharpes.sort()
    alpha = (1.0 - confidence) / 2.0
    return {
        "observed_sharpe": observed,
        "ci_lower": _percentile_sorted(sharpes, alpha),
        "ci_upper": _percentile_sorted(sharpes, 1.0 - alpha),
        "median_sharpe": _percentile_sorted(sharpes, 0.5),
        "prob_positive": sum(1 for value in sharpes if value > 0.0) / len(sharpes),
    }
