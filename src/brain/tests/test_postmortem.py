import unittest

from postmortem import classify_trade, review


class FakeClient:
    def __init__(self, trades):
        self._trades = trades
        self._rows = []

    def trades(self, limit=200):
        return self._trades

    def postmortems(self, limit=200):
        return self._rows

    def record_postmortem(self, row):
        self._rows.append(row)
        return {"status": "recorded"}


class PostmortemTests(unittest.TestCase):
    def test_normal_loss_is_variance(self) -> None:
        result = classify_trade({"r_multiple": -0.6, "exit_reason": "sl/tp"})
        self.assertEqual(result["category"], "normal_variance")
        self.assertFalse(result["rewrite_allowed"])

    def test_loss_beyond_stop_is_regime(self) -> None:
        result = classify_trade({"r_multiple": -2.5, "exit_reason": "sl/tp"})
        self.assertEqual(result["category"], "regime_shift")
        self.assertTrue(result["rewrite_allowed"])

    def test_review_is_idempotent(self) -> None:
        client = FakeClient([{"ticket": "1", "r_multiple": -0.4}, {"ticket": "2", "r_multiple": 1.2}])
        self.assertEqual(review(client), 2)
        self.assertEqual(review(client), 0)
        self.assertEqual(len(client.postmortems()), 2)
