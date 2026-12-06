import unittest
from datetime import UTC

from news_feed import from_ff


class FeedTests(unittest.TestCase):
    def test_maps_high_impact_usd_to_tier1(self) -> None:
        events = from_ff(
            [
                {
                    "title": "CPI",
                    "country": "USD",
                    "impact": "High",
                    "date": "2026-12-10T08:30:00-05:00",
                }
            ]
        )
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].tier, 1)
        self.assertEqual(events[0].at.tzinfo, UTC)
        self.assertEqual(events[0].at.hour, 13)

    def test_drops_other_currencies(self) -> None:
        events = from_ff(
            [
                {
                    "title": "ECB",
                    "country": "EUR",
                    "impact": "High",
                    "date": "2026-12-10T08:30:00-05:00",
                }
            ]
        )
        self.assertEqual(events, [])

    def test_maps_medium_to_tier2(self) -> None:
        events = from_ff(
            [
                {
                    "title": "PMI",
                    "country": "USD",
                    "impact": "Medium",
                    "date": "2026-12-10T14:45:00+00:00",
                }
            ]
        )
        self.assertEqual(events[0].tier, 2)

    def test_ignores_unknown_impact_and_bad_dates(self) -> None:
        rows = [
            {
                "title": "x",
                "country": "USD",
                "impact": "Holiday",
                "date": "2026-12-10T08:30:00+00:00",
            },
            {"title": "y", "country": "USD", "impact": "High", "date": "not-a-date"},
        ]
        self.assertEqual(from_ff(rows), [])
