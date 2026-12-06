import unittest

from sil import (
    LOGIC,
    NEWS,
    NORMAL,
    REGIME,
    REWRITE_CATEGORIES,
    Outcome,
    classify,
    proposal,
    rewrite_allowed,
)


class SilTests(unittest.TestCase):
    def test_logic_bug_wins(self) -> None:
        self.assertEqual(classify(Outcome(pnl_r=-1, logic_bug=True)), LOGIC)

    def test_regime_shift_allows_rewrite(self) -> None:
        category = classify(Outcome(pnl_r=-1, regime_shift=True))
        self.assertEqual(category, REGIME)
        self.assertTrue(rewrite_allowed(category))

    def test_news_shock_does_not_rewrite(self) -> None:
        category = classify(Outcome(pnl_r=-1, news_within_30m=True))
        self.assertEqual(category, NEWS)
        self.assertFalse(rewrite_allowed(category))

    def test_slippage_is_an_execution_problem(self) -> None:
        self.assertEqual(
            classify(Outcome(pnl_r=-1, slippage_r=0.2)), "liquidity_slippage"
        )

    def test_plain_loss_is_variance(self) -> None:
        self.assertEqual(classify(Outcome(pnl_r=-0.4)), NORMAL)

    def test_proposal_carries_verdict(self) -> None:
        payload = proposal(Outcome(pnl_r=-1), NORMAL, {"bar": 1})
        self.assertFalse(payload["rewrite_allowed"])
        self.assertIn(NORMAL, payload["category"])
        self.assertIn(NORMAL, REWRITE_CATEGORIES | {NORMAL})
