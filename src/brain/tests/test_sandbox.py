import unittest

from rsi import sandbox


def result(n, expectancy):
    return {"out_of_sample": {"n": n, "expectancy_r": expectancy}}


class SandboxTests(unittest.TestCase):
    def test_passes_when_better_and_sampled(self) -> None:
        passed, details = sandbox(result(20, 0.3), result(20, 0.1))
        self.assertTrue(passed)
        self.assertTrue(details["passed"])

    def test_rejects_thin_sample(self) -> None:
        passed, _ = sandbox(result(2, 0.9), result(20, 0.1))
        self.assertFalse(passed)

    def test_rejects_worse_expectancy(self) -> None:
        passed, _ = sandbox(result(20, 0.05), result(20, 0.2))
        self.assertFalse(passed)
