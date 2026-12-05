import unittest

from runner import poll_seconds


class PollingTests(unittest.TestCase):
    def test_m1_polls_every_five_seconds(self) -> None:
        self.assertEqual(poll_seconds({"timeframe": "M1", "params": {}}), 5.0)

    def test_m5_polls_every_ten_seconds(self) -> None:
        self.assertEqual(poll_seconds({"timeframe": "M5", "params": {}}), 10.0)

    def test_slow_timeframes_keep_the_default(self) -> None:
        self.assertEqual(poll_seconds({"timeframe": "M15", "params": {}}), 30.0)

    def test_workspace_can_override_the_poll(self) -> None:
        self.assertEqual(poll_seconds({"timeframe": "M15", "params": {"poll_seconds": 3}}), 3.0)

    def test_override_is_capped(self) -> None:
        self.assertEqual(poll_seconds({"timeframe": "M1", "params": {"poll_seconds": 600}}), 60.0)
