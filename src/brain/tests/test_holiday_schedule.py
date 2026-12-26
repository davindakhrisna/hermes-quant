from __future__ import annotations

import unittest
from datetime import UTC, datetime

import simulation


class HolidayScheduleTests(unittest.TestCase):
    def test_christmas_eve_early_close_and_christmas_day_winter_dst(self) -> None:
        # 2026-12-24 (Thursday, EST = UTC-5): early close 13:00 ET (18:00 UTC).
        open_ts = int(
            datetime(2026, 12, 24, 16, 30, tzinfo=UTC).timestamp()
        )  # 11:30 ET
        block_ts = int(
            datetime(2026, 12, 24, 17, 15, tzinfo=UTC).timestamp()
        )  # 12:15 ET
        flatten_ts = int(
            datetime(2026, 12, 24, 17, 50, tzinfo=UTC).timestamp()
        )  # 12:50 ET
        self.assertFalse(simulation.schedule_block_entry(open_ts, True, True))
        self.assertFalse(simulation.schedule_should_flatten(open_ts, True, True))
        self.assertTrue(simulation.schedule_block_entry(block_ts, True, True))
        self.assertFalse(simulation.schedule_should_flatten(block_ts, True, True))
        self.assertTrue(simulation.schedule_block_entry(flatten_ts, True, True))
        self.assertTrue(simulation.schedule_should_flatten(flatten_ts, True, True))

        # 2026-12-25 (Friday): Christmas Day full close.
        xmas_ts = int(datetime(2026, 12, 25, 15, 0, tzinfo=UTC).timestamp())
        self.assertTrue(simulation.schedule_block_entry(xmas_ts, True, False))
        self.assertTrue(simulation.schedule_should_flatten(xmas_ts, True, False))

    def test_summer_dst_independence_day_and_good_friday(self) -> None:
        # 2026-07-03 (Friday observed July 4, EDT = UTC-4).
        july4_obs = int(datetime(2026, 7, 3, 14, 0, tzinfo=UTC).timestamp())
        self.assertTrue(simulation.schedule_block_entry(july4_obs, False, True))
        self.assertTrue(simulation.schedule_should_flatten(july4_obs, False, True))

        # 2027-03-26 Good Friday.
        gf_2027 = int(datetime(2027, 3, 26, 15, 0, tzinfo=UTC).timestamp())
        self.assertTrue(simulation.schedule_block_entry(gf_2027, True, False))

        # Normal summer weekday 10:00 EDT (14:00 UTC) must remain open.
        normal_summer = int(datetime(2026, 7, 7, 14, 0, tzinfo=UTC).timestamp())
        self.assertFalse(simulation.schedule_block_entry(normal_summer, True, True))
        self.assertFalse(simulation.schedule_should_flatten(normal_summer, True, True))


if __name__ == "__main__":
    unittest.main()
