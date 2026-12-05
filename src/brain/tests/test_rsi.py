import unittest

from rsi import best_candidate, preferred_family, should_improve, win_rate


def trade(r):
    return {"r_multiple": r}


def candidate(n, expectancy, family="donchian-breakout"):
    return {"family": family, "params": {}, "out_of_sample": {"n": n, "expectancy_r": expectancy}}


class WinRateTests(unittest.TestCase):
    def test_counts_only_positive_r(self) -> None:
        self.assertEqual(win_rate([trade(1), trade(-1), trade(0), trade(2)]), 50.0)

    def test_empty_is_zero(self) -> None:
        self.assertEqual(win_rate([]), 0.0)

    def test_improves_only_below_target_with_sample(self) -> None:
        self.assertTrue(should_improve(40, 55, 30))
        self.assertFalse(should_improve(60, 55, 30))
        self.assertFalse(should_improve(10, 55, 29))


class PreferenceTests(unittest.TestCase):
    def test_preferred_family_from_winners(self) -> None:
        similar = [
            {"r": 1.5, "family": "mean-reversion"},
            {"r": 0.5, "family": "mean-reversion"},
            {"r": -1, "family": "scalp-momentum"},
        ]
        self.assertEqual(preferred_family(similar), "mean-reversion")

    def test_no_winners_means_no_hint(self) -> None:
        self.assertIsNone(preferred_family([{"r": -1, "family": "scalp-momentum"}]))

    def test_best_candidate_prefers_sampled_rows(self) -> None:
        chosen = best_candidate([candidate(2, 0.9), candidate(10, -0.2)])
        self.assertEqual(chosen["out_of_sample"]["n"], 10)
