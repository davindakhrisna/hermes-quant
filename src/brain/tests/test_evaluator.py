import unittest

from evaluator import Metrics, from_rs, should_rewrite


class EvaluatorTests(unittest.TestCase):
    def test_empty_sample_is_not_enough(self) -> None:
        rewrite, reason = should_rewrite(from_rs([]))
        self.assertFalse(rewrite)
        self.assertIn("insufficient", reason)

    def test_small_sample_never_rewrites(self) -> None:
        rewrite, _ = should_rewrite(from_rs([-1.0] * 50))
        self.assertFalse(rewrite)

    def test_healthy_strategy_is_left_alone(self) -> None:
        metrics = Metrics(n=200, expectancy_r=0.2, profit_factor=1.5, max_drawdown_pct=8.0, last_50_expectancy_r=0.1)
        rewrite, _ = should_rewrite(metrics)
        self.assertFalse(rewrite)

    def test_degraded_strategy_triggers_rewrite(self) -> None:
        metrics = Metrics(n=200, expectancy_r=0.05, profit_factor=1.1, max_drawdown_pct=15.0, last_50_expectancy_r=-0.1)
        rewrite, reason = should_rewrite(metrics)
        self.assertTrue(rewrite)
        self.assertIn("expectancy", reason)

    def test_high_win_rate_alone_does_not_save_it(self) -> None:
        metrics = Metrics(n=200, expectancy_r=0.01, profit_factor=1.02, max_drawdown_pct=14.0, last_50_expectancy_r=0.01)
        self.assertTrue(should_rewrite(metrics)[0])

    def test_from_rs_computes_metrics(self) -> None:
        metrics = from_rs([2.0, -1.0] * 100)
        self.assertEqual(metrics.n, 200)
        self.assertAlmostEqual(metrics.expectancy_r, 0.5)
        self.assertGreater(metrics.profit_factor, 1.0)
