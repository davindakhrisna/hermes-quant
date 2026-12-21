import io
import json
import tempfile
import unittest
import urllib.error
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

import news_service
from news import Event, halt_state
from news_service import AtrRatioCache, needs_atr_ratio, sync_news_halt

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

    def test_needs_atr_ratio_only_in_tier1_post_cooldown_window(self) -> None:
        t1 = [Event("CPI", T0, 1)]
        t2 = [Event("PMI", T0, 2)]
        self.assertFalse(needs_atr_ratio(T0 - timedelta(minutes=10), t1))
        self.assertFalse(needs_atr_ratio(T0 + timedelta(minutes=20), t1))
        self.assertTrue(needs_atr_ratio(T0 + timedelta(minutes=45), t1))
        self.assertFalse(needs_atr_ratio(T0 + timedelta(minutes=95), t1))
        self.assertFalse(needs_atr_ratio(T0 + timedelta(minutes=45), t2))

    def test_atr_ratio_cache_reuses_within_ttl_and_refreshes_after(self) -> None:
        cache = AtrRatioCache(ttl_seconds=60.0)
        with mock.patch(
            "news_service.current_atr_ratio", side_effect=[1.25, 1.80]
        ) as patched:
            self.assertEqual(cache.get(object(), now_mono=100.0), 1.25)
            self.assertEqual(cache.get(object(), now_mono=130.0), 1.25)
            self.assertEqual(patched.call_count, 1)
            self.assertEqual(cache.get(object(), now_mono=161.0), 1.80)
            self.assertEqual(patched.call_count, 2)


class CalendarRefreshTests(unittest.TestCase):
    def _patches(self, seed: Path, cache: Path):
        return mock.patch.multiple(
            news_service,
            CALENDAR=str(seed),
            CALENDAR_CACHE=str(cache),
            CACHE_SECONDS=1800.0,
            RETRY_SECONDS=600.0,
            SOURCE="forexfactory",
            _cache_loaded=False,
            _cache_events=[],
            _next_refresh_at=0.0,
        )

    def test_events_now_refreshes_persists_and_reuses_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seed = root / "seed.json"
            cache = root / "state" / "calendar.json"
            seed.write_text(
                json.dumps(
                    [{"name": "OLD", "at": T0.isoformat(), "tier": 1}]
                ),
                encoding="utf-8",
            )
            fetcher = mock.Mock(return_value=[Event("CPI", T0, 1)])
            with (
                self._patches(seed, cache),
                mock.patch.object(news_service, "fetch_feed", fetcher),
                mock.patch.object(news_service.time, "time", return_value=1000.0),
            ):
                self.assertEqual(news_service.events_now(), [Event("CPI", T0, 1)])
                self.assertEqual(fetcher.call_count, 1)
                self.assertTrue(cache.exists())
                self.assertEqual(
                    news_service.load(str(cache)), [Event("CPI", T0, 1)]
                )
                news_service.events_now()
                self.assertEqual(fetcher.call_count, 1)
                fetcher.return_value = [Event("NFP", T0 + timedelta(days=1), 1)]
                with mock.patch.object(
                    news_service.time, "time", return_value=2801.0
                ):
                    self.assertEqual(
                        news_service.events_now(),
                        [Event("NFP", T0 + timedelta(days=1), 1)],
                    )
                self.assertEqual(fetcher.call_count, 2)
                self.assertEqual(
                    news_service.load(str(cache)),
                    [Event("NFP", T0 + timedelta(days=1), 1)],
                )

    def test_events_now_falls_back_to_persisted_cache_and_backs_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seed = root / "seed.json"
            cache = root / "state" / "calendar.json"
            seed.write_text("[]", encoding="utf-8")
            cache.parent.mkdir(parents=True)
            cache.write_text(
                json.dumps(
                    [{"name": "CACHED", "at": T0.isoformat(), "tier": 2}]
                ),
                encoding="utf-8",
            )
            fetcher = mock.Mock(side_effect=OSError("429"))
            with (
                self._patches(seed, cache),
                mock.patch.object(news_service, "fetch_feed", fetcher),
                mock.patch.object(news_service.time, "time", return_value=1000.0),
            ):
                self.assertEqual(
                    news_service.events_now(), [Event("CACHED", T0, 2)]
                )
                self.assertEqual(fetcher.call_count, 1)
                news_service.events_now()
                self.assertEqual(fetcher.call_count, 1)
                with mock.patch.object(
                    news_service.time, "time", return_value=1601.0
                ):
                    self.assertEqual(
                        news_service.events_now(), [Event("CACHED", T0, 2)]
                    )
                self.assertEqual(fetcher.call_count, 2)

    def test_events_now_falls_back_to_seed_when_cache_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seed = root / "seed.json"
            cache = root / "state" / "calendar.json"
            seed.write_text(
                json.dumps(
                    [{"name": "SEED", "at": T0.isoformat(), "tier": 1}]
                ),
                encoding="utf-8",
            )
            with (
                self._patches(seed, cache),
                mock.patch.object(
                    news_service, "fetch_feed", side_effect=OSError("unavailable")
                ),
                mock.patch.object(news_service.time, "time", return_value=1000.0),
            ):
                self.assertEqual(news_service.events_now(), [Event("SEED", T0, 1)])

    def test_events_now_does_not_overwrite_cache_with_empty_feed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seed = root / "seed.json"
            cache = root / "state" / "calendar.json"
            seed.write_text("[]", encoding="utf-8")
            cache.parent.mkdir(parents=True)
            cache.write_text(
                json.dumps(
                    [{"name": "KEEP", "at": T0.isoformat(), "tier": 1}]
                ),
                encoding="utf-8",
            )
            with (
                self._patches(seed, cache),
                mock.patch.object(news_service, "fetch_feed", return_value=[]),
                mock.patch.object(news_service.time, "time", return_value=1000.0),
            ):
                self.assertEqual(news_service.events_now(), [Event("KEEP", T0, 1)])
                self.assertEqual(
                    news_service.load(str(cache)), [Event("KEEP", T0, 1)]
                )
