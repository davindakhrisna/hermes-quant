import unittest

from runner import position_size


class SizingTests(unittest.TestCase):
    def test_risks_requested_percent(self) -> None:
        # 10000 equity, 0.25% risk = 25 currency; stop 10 points, 1 currency/point
        volume = position_size(10000, 0.25, 10, 0.01, 0.01, 0.01, 0.01)
        self.assertAlmostEqual(volume, 2.5, places=6)

    def test_floors_to_step(self) -> None:
        volume = position_size(10000, 0.25, 10, 0.01, 0.1, 0.1, 0.1)
        self.assertAlmostEqual(volume, 0.2, places=6)

    def test_never_below_minimum(self) -> None:
        volume = position_size(100, 0.25, 100, 0.01, 1.0, 0.01, 0.01)
        self.assertAlmostEqual(volume, 0.01, places=6)

    def test_zero_stop_is_not_traded(self) -> None:
        self.assertEqual(position_size(10000, 0.25, 0, 0.01, 1.0, 0.01, 0.01), 0.0)
