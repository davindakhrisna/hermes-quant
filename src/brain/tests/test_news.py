import unittest
from datetime import datetime, timedelta, timezone

from news import Event, halt_state

T0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


class NewsTests(unittest.TestCase):
    def test_tier1_halts_two_hours_before(self) -> None:
        halted, reason = halt_state(T0 - timedelta(minutes=90), [Event("CPI", T0, 1)])
        self.assertTrue(halted)
        self.assertIn("CPI", reason)

    def test_tier1_does_not_halt_earlier(self) -> None:
        halted, _ = halt_state(T0 - timedelta(minutes=130), [Event("CPI", T0, 1)])
        self.assertFalse(halted)

    def test_tier2_halts_thirty_minutes_before(self) -> None:
        halted, _ = halt_state(T0 - timedelta(minutes=20), [Event("PMI", T0, 2)])
        self.assertTrue(halted)
        self.assertFalse(halt_state(T0 - timedelta(minutes=40), [Event("PMI", T0, 2)])[0])

    def test_cooldown_after_release(self) -> None:
        self.assertTrue(halt_state(T0 + timedelta(minutes=20), [Event("CPI", T0, 1)])[0])

    def test_resume_needs_normal_volatility(self) -> None:
        event = [Event("CPI", T0, 1)]
        now = T0 + timedelta(minutes=45)
        self.assertFalse(halt_state(now, event, atr_ratio=1.0)[0])
        self.assertTrue(halt_state(now, event, atr_ratio=2.0)[0])

    def test_tier3_never_halts(self) -> None:
        self.assertFalse(halt_state(T0, [Event("minor", T0, 3)])[0])
