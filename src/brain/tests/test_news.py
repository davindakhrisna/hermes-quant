import io
import unittest
import urllib.error
from datetime import UTC, datetime, timedelta

from news import Event, halt_state
from news_service import sync_news_halt

T0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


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
        self.assertFalse(
            halt_state(T0 - timedelta(minutes=40), [Event("PMI", T0, 2)])[0]
        )

    def test_cooldown_after_release(self) -> None:
        self.assertTrue(
            halt_state(T0 + timedelta(minutes=20), [Event("CPI", T0, 1)])[0]
        )

    def test_resume_needs_normal_volatility(self) -> None:
        event = [Event("CPI", T0, 1)]
        now = T0 + timedelta(minutes=45)
        self.assertFalse(halt_state(now, event, atr_ratio=1.0)[0])
        self.assertTrue(halt_state(now, event, atr_ratio=2.0)[0])

    def test_tier3_never_halts(self) -> None:
        self.assertFalse(halt_state(T0, [Event("minor", T0, 3)])[0])

    def test_sync_news_halt_recovers_after_restart_and_ignores_409(self) -> None:
        class FakeClient:
            def __init__(self, fail_409: bool = False) -> None:
                self.resumed = 0
                self.fail_409 = fail_409

            def state(self) -> dict:
                return {"halted": True}

            def halt(self, _reason: str) -> dict:
                return {}

            def resume(self) -> dict:
                self.resumed += 1
                if self.fail_409:
                    raise urllib.error.HTTPError(
                        "http://core/api/resume", 409, "conflict", {}, io.BytesIO(b"")
                    )
                return {}

        # Container restarted while halted after window ended -> clears news halt
        c1 = FakeClient(fail_409=False)
        still = sync_news_halt(
            c1, T0 + timedelta(hours=2), [Event("CPI", T0, 1)], False
        )
        self.assertFalse(still)
        self.assertEqual(c1.resumed, 1)

        # Manual/kill halt active -> core returns 409, news service ignores safely
        c2 = FakeClient(fail_409=True)
        still2 = sync_news_halt(
            c2, T0 + timedelta(hours=2), [Event("CPI", T0, 1)], False
        )
        self.assertFalse(still2)
        self.assertEqual(c2.resumed, 1)
