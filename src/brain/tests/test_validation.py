"""Unit tests for pure-stdlib statistical validation primitives."""

from __future__ import annotations

import math
import random
import statistics
import unittest
from itertools import pairwise

from backtest.validation import (
    GAUSSIAN_KURTOSIS,
    benjamini_hochberg,
    bootstrap_sharpe_ci,
    deflated_sharpe_ratio,
    expected_maximum_sharpe,
    moment_shape,
    probabilistic_sharpe_ratio,
    probability_of_backtest_overfitting,
    sharpe_ratio,
)


class SharpeTests(unittest.TestCase):
    def test_sharpe_is_per_observation_and_honours_ddof(self) -> None:
        values = [0.01, -0.005, 0.02, 0.0, 0.015]
        self.assertAlmostEqual(
            sharpe_ratio(values, ddof=1) / sharpe_ratio(values, ddof=0),
            math.sqrt((len(values) - 1) / len(values)),
            places=10,
        )

    def test_sharpe_is_nan_without_dispersion_and_rejects_short_samples(self) -> None:
        self.assertTrue(math.isnan(sharpe_ratio([0.01] * 50)))
        with self.assertRaises(ValueError):
            sharpe_ratio([0.01])
        with self.assertRaises(ValueError):
            sharpe_ratio([0.01, float("nan")])


class ProbabilisticSharpeTests(unittest.TestCase):
    def test_psr_matches_the_gaussian_closed_form(self) -> None:
        sharpe, n = 0.10, 500
        expected = statistics.NormalDist().cdf(
            sharpe * math.sqrt(n - 1) / math.sqrt(1 + 0.5 * sharpe**2)
        )
        self.assertAlmostEqual(
            probabilistic_sharpe_ratio(sharpe, n), expected, places=12
        )

    def test_psr_rises_with_sample_length_and_falls_with_tail_risk(self) -> None:
        self.assertGreater(
            probabilistic_sharpe_ratio(0.05, 1000),
            probabilistic_sharpe_ratio(0.05, 100),
        )
        base = probabilistic_sharpe_ratio(0.10, 500)
        skewed = probabilistic_sharpe_ratio(0.10, 500, skew=-1.5)
        fat = probabilistic_sharpe_ratio(0.10, 500, kurtosis=12.0)
        self.assertLess(skewed, base)
        self.assertLess(fat, base)

    def test_psr_rejects_invalid_inputs(self) -> None:
        with self.assertRaises(ValueError):
            probabilistic_sharpe_ratio(0.10, 500, kurtosis=0.0)
        with self.assertRaises(ValueError):
            probabilistic_sharpe_ratio(0.10, 10)
        with self.assertRaises(ValueError):
            probabilistic_sharpe_ratio(0.10, 500, benchmark_sharpe=float("nan"))
        with self.assertRaises(ValueError):
            probabilistic_sharpe_ratio(0.10, 500, skew=float("inf"))

    def test_moment_shape_reports_non_excess_kurtosis(self) -> None:
        self.assertEqual(moment_shape([-1.0, 1.0]), (0.0, 1.0))
        skew, kurtosis = moment_shape([0.0] * 98 + [-1.0, 1.0])
        self.assertAlmostEqual(skew, 0.0, places=12)
        self.assertGreater(kurtosis, GAUSSIAN_KURTOSIS)


class DeflatedSharpeTests(unittest.TestCase):
    def test_expected_maximum_grows_with_trials_and_dispersion(self) -> None:
        self.assertEqual(expected_maximum_sharpe(1, 0.1), 0.0)
        self.assertEqual(expected_maximum_sharpe(100, 0.0), 0.0)
        self.assertGreater(
            expected_maximum_sharpe(100, 0.1),
            expected_maximum_sharpe(10, 0.1),
        )
        self.assertGreater(
            expected_maximum_sharpe(100, 0.2),
            expected_maximum_sharpe(100, 0.1),
        )
        with self.assertRaises(ValueError):
            expected_maximum_sharpe(100, float("nan"))
        with self.assertRaises(ValueError):
            expected_maximum_sharpe(0, 0.1)

    def test_deflated_sharpe_bites_when_many_trials_are_admitted(self) -> None:
        single = deflated_sharpe_ratio(0.12, 1, 500, 0.1)
        searched = deflated_sharpe_ratio(0.12, 500, 500, 0.1)
        self.assertEqual(single.expected_maximum_sharpe, 0.0)
        self.assertGreater(single.deflated_sharpe_ratio, searched.deflated_sharpe_ratio)
        self.assertGreater(searched.expected_maximum_sharpe, 0.0)
        self.assertGreater(single.deflated_sharpe_ratio, 0.5)
        with self.assertRaises(ValueError):
            deflated_sharpe_ratio(0.12, 1, 500, 0.1, confidence=1.0)


class BenjaminiHochbergTests(unittest.TestCase):
    def test_bh_finds_planted_signals_and_preserves_input_order(self) -> None:
        p_values = [0.9, 1e-8, 0.4, 2e-8, 0.025]
        result = benjamini_hochberg(p_values, fdr=0.05)
        self.assertEqual(result.rejected, (False, True, False, True, True))
        self.assertEqual(result.n_rejected, 3)
        self.assertAlmostEqual(result.threshold, 0.025)

    def test_bh_adjusted_values_are_monotone_and_bounded(self) -> None:
        rng = random.Random(3)
        p_values = [rng.random() for _ in range(200)]
        result = benjamini_hochberg(p_values)
        order = sorted(range(len(p_values)), key=lambda index: p_values[index])
        adjusted = [result.adjusted_p_values[index] for index in order]
        self.assertTrue(all(0.0 <= value <= 1.0 for value in adjusted))
        self.assertTrue(all(b >= a - 1e-15 for a, b in pairwise(adjusted)))

    def test_bh_rejects_invalid_inputs(self) -> None:
        for bad in ([], [0.5, 1.5], [0.5, -0.1], [0.5, float("nan")]):
            with self.assertRaises(ValueError):
                benjamini_hochberg(bad)
        with self.assertRaises(ValueError):
            benjamini_hochberg([0.01, 0.02], fdr=0.0)


class OverfittingTests(unittest.TestCase):
    def _matrix(self, seed: int, rows: int, cols: int, edge_col: int | None = None):
        rng = random.Random(seed)
        data = [[rng.gauss(0.0, 0.01) for _ in range(cols)] for _ in range(rows)]
        if edge_col is not None:
            for row in data:
                row[edge_col] += 0.004
        return data

    def test_pure_noise_lands_near_one_half_and_a_real_edge_collapses_pbo(self) -> None:
        noise = probability_of_backtest_overfitting(self._matrix(4, 480, 8), n_splits=8)
        self.assertGreater(noise.pbo, 0.25)
        self.assertLess(noise.pbo, 0.80)
        edged = probability_of_backtest_overfitting(
            self._matrix(5, 480, 8, edge_col=3), n_splits=8
        )
        self.assertLess(edged.pbo, 0.05)
        self.assertEqual(noise.n_strategies, 8)
        self.assertEqual(noise.n_splits, math.comb(8, 4))
        self.assertEqual(
            noise.pbo, sum(1 for x in noise.logits if x <= 0) / len(noise.logits)
        )

    def test_pbo_reports_trimmed_rows_and_validates_shape(self) -> None:
        data = self._matrix(7, 435, 4)
        result = probability_of_backtest_overfitting(data, n_splits=8)
        self.assertEqual(result.dropped_observations, 435 - (435 // 8) * 8)
        self.assertEqual(result.n_observations, (435 // 8) * 8)
        with self.assertRaises(ValueError):
            probability_of_backtest_overfitting(data, n_splits=7)
        with self.assertRaises(ValueError):
            probability_of_backtest_overfitting([[0.1], [0.2], [0.3]], n_splits=4)
        with self.assertRaises(ValueError):
            probability_of_backtest_overfitting(
                [[0.1, 0.2], [0.1, float("nan")]], n_splits=4
            )


class BootstrapTests(unittest.TestCase):
    def test_bootstrap_is_seeded_and_brackets_observed_sharpe(self) -> None:
        rs = [0.4, -1.0, 0.6, -0.8, 1.2, -1.0, 0.2, 1.5, -1.0, 0.9]
        first = bootstrap_sharpe_ci(rs, n_bootstrap=200, seed=42)
        second = bootstrap_sharpe_ci(rs, n_bootstrap=200, seed=42)
        self.assertEqual(first, second)
        self.assertLessEqual(first["ci_lower"], first["median_sharpe"])
        self.assertLessEqual(first["median_sharpe"], first["ci_upper"])
        self.assertTrue(0.0 <= first["prob_positive"] <= 1.0)

    def test_bootstrap_validates_inputs(self) -> None:
        with self.assertRaises(ValueError):
            bootstrap_sharpe_ci([0.1, 0.2, 0.3, 0.4])
        with self.assertRaises(ValueError):
            bootstrap_sharpe_ci([0.1] * 10)
        with self.assertRaises(ValueError):
            bootstrap_sharpe_ci([0.1, -0.1, 0.2, -0.2, 0.3], n_bootstrap=0)


if __name__ == "__main__":
    unittest.main()
