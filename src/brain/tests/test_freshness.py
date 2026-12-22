import unittest

from runner import bars_fresh


class FreshnessTests(unittest.TestCase):
    def test_fresh_bar_is_tradable(self) -> None:
        self.assertTrue(bars_fresh(0, 900, "M15"))

    def test_stale_bar_is_rejected(self) -> None:
        self.assertFalse(bars_fresh(0, 900 * 3, "M15"))

    def test_slightly_late_tick_is_still_accepted(self) -> None:
        self.assertTrue(bars_fresh(0, 1200, "M15"))

    def test_unknown_timeframe_uses_fifteen_minutes(self) -> None:
        self.assertFalse(bars_fresh(0, 900 * 3, "M7"))

    def test_future_timestamp_is_rejected(self) -> None:
        self.assertFalse(bars_fresh(10_000, 9_000, "M15"))
