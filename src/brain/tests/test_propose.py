import unittest

from propose import select


def candidate(n, expectancy, lookback=20):
    return {"params": {"lookback": lookback}, "out_of_sample": {"n": n, "expectancy_r": expectancy}}


class SelectTests(unittest.TestCase):
    def test_keeps_only_positive_out_of_sample(self) -> None:
        chosen = select([candidate(10, 0.2), candidate(10, -0.1), candidate(3, 0.9)])
        self.assertEqual([c["params"]["lookback"] for c in chosen], [20])
        self.assertEqual(len(chosen), 1)

    def test_ranks_by_out_of_sample_expectancy(self) -> None:
        chosen = select([candidate(10, 0.1), candidate(10, 0.4), candidate(10, 0.2)])
        self.assertEqual([c["out_of_sample"]["expectancy_r"] for c in chosen], [0.4, 0.2, 0.1])

    def test_limit_is_respected(self) -> None:
        chosen = select([candidate(10, 0.1 + i / 100) for i in range(10)], limit=3)
        self.assertEqual(len(chosen), 3)
