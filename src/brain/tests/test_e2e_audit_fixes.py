"""Regression tests for E2E production audit fixes."""

from __future__ import annotations

import io
import time
import unittest
import urllib.error
from contextlib import redirect_stdout
from datetime import UTC, datetime
from unittest import mock

import news_service
import runner


def _bars(last_ts: int, count: int = 60, step: int = 900) -> list[dict]:
    start = last_ts - (count - 1) * step
    return [
        {
            "ts": start + i * step,
            "open": 27900.0,
            "high": 27920.0,
            "low": 27880.0,
            "close": 27910.0,
            "volume": 100,
        }
        for i in range(count)
    ]


def _symbol() -> dict:
    return {
        "name": "NDX100",
        "contract_size": 10.0,
        "tick_size": 0.01,
        "tick_value": 0.1,
        "volume_min": 0.01,
        "volume_max": 40.0,
        "volume_step": 0.01,
        "digits": 2,
    }


def _workspace() -> dict:
    return {
        "id": 67,
        "instrument": "USTEC",
        "symbol": "NDX100",
        "timeframe": "M15",
        "session_start_utc": "00:00",
        "session_end_utc": "23:59",
        "strategy_family": "technical-basic",
        "paused": False,
        "entries_today": 0,
        "params": {"risk_pct": 1.0, "max_trades_per_day": 5},
    }


def _settings(**overrides) -> dict:
    base = {
        "allow_live": True,
        "execution_mode": "full",
        "max_risk_pct": 1.0,
        "no_weekend_holding": False,
        "no_overnight_holding": False,
        "schedule_block_entry": False,
        "schedule_should_flatten": False,
        "schedule_flatten_reason": "",
    }
    base.update(overrides)
    return base


class E2EAuditFixesTests(unittest.TestCase):
    def test_stage1_preclose_warning_uses_guardrails_allow_live_when_state_omits_it(
        self,
    ) -> None:
        now_i = int(time.time())
        span = 900
        # Position forming bar so sec_left is within lead_seconds (e.g. 120s left)
        forming_open = now_i - (span - 120)
        last_ts = forming_open - span

        class PreCloseStrat:
            def signal(self, bars):
                return 0 if len(bars) <= 60 else -1

            def stop_distance(self, _bars):
                return 80.0

            def targets(self, _side, _entry, _dist):
                return (28000.0, 27750.0)

        with (
            mock.patch.object(
                runner.core_client, "enqueue_notification", return_value={}
            ) as notify,
            mock.patch.object(
                runner.core_client,
                "state",
                return_value={
                    "halted": False,
                    "live_workspace_id": 67,
                    "open_positions": 0,
                    "equity": 4731.81,
                },
            ),
            mock.patch.object(
                runner.core_client, "workspace", return_value=_workspace()
            ),
            mock.patch.object(
                runner.core_client, "settings", return_value=_settings(allow_live=True)
            ),
            mock.patch.object(
                runner.core_client,
                "bars",
                side_effect=lambda _s, _tf, _n, include_forming=False: (
                    _bars(last_ts + span, 61, span)
                    if include_forming
                    else _bars(last_ts, 60, span)
                ),
            ),
            mock.patch.object(runner.core_client, "symbol", return_value=_symbol()),
            mock.patch.object(
                runner.core_client,
                "price",
                return_value={"bid": 27910.0, "ask": 27911.0},
            ),
            mock.patch.object(
                runner.core_client,
                "whatsapp_runtime",
                return_value={"verified": True, "lead_seconds": 300},
            ),
            mock.patch.object(runner.postmortem, "review", return_value=0),
            mock.patch.object(
                runner.rsi, "evaluate_rsi_trigger", return_value={"pending": False}
            ),
            mock.patch.object(runner, "make_strategy", return_value=PreCloseStrat()),
            mock.patch.object(runner, "_wait", return_value=True),
            redirect_stdout(io.StringIO()),
        ):
            runner.main(stop_event=None)
        self.assertGreaterEqual(notify.call_count, 1)
        self.assertEqual(notify.call_args.args[0], "pre_alert")

    def test_runner_notifies_on_unknown_503_and_logs_historical_rsi_accurately(
        self,
    ) -> None:
        now_i = int(time.time())
        last_ts = now_i - 60

        class SellStrat:
            def signal(self, _bars):
                return -1

            def stop_distance(self, _bars):
                return 80.0

            def targets(self, _side, _entry, _dist):
                return (28037.5, 27664.71)

        err_503 = urllib.error.HTTPError(
            url="http://core:8080/api/intents",
            code=503,
            msg="Service Unavailable",
            hdrs={},
            fp=io.BytesIO(
                b'{"state":"unknown","reason":"gui order not confirmed within 12.0s"}'
            ),
        )
        out = io.StringIO()
        with (
            mock.patch.object(
                runner.core_client, "enqueue_notification", return_value={}
            ) as notify,
            mock.patch.object(
                runner.core_client, "record_copilot_signal", return_value={"id": 1}
            ),
            mock.patch.object(runner.core_client, "place", side_effect=err_503),
            mock.patch.object(
                runner.core_client,
                "state",
                return_value={
                    "halted": False,
                    "live_workspace_id": 67,
                    "open_positions": 0,
                    "equity": 4731.81,
                },
            ),
            mock.patch.object(
                runner.core_client, "workspace", return_value=_workspace()
            ),
            mock.patch.object(
                runner.core_client, "settings", return_value=_settings(allow_live=True)
            ),
            mock.patch.object(
                runner.core_client, "bars", return_value=_bars(last_ts, 60, 900)
            ),
            mock.patch.object(runner.core_client, "symbol", return_value=_symbol()),
            mock.patch.object(
                runner.core_client,
                "price",
                return_value={"bid": 27913.0, "ask": 27914.0},
            ),
            mock.patch.object(
                runner.core_client,
                "whatsapp_runtime",
                return_value={"verified": True, "lead_seconds": 0},
            ),
            mock.patch.object(runner.postmortem, "review", return_value=0),
            mock.patch.object(
                runner.rsi,
                "evaluate_rsi_trigger",
                return_value={
                    "pending": True,
                    "failed_replay_test_id": 67,
                    "workspace": {"id": 69, "paused": False},
                },
            ),
            mock.patch.object(runner, "make_strategy", return_value=SellStrat()),
            mock.patch.object(runner, "_wait", return_value=True),
            redirect_stdout(out),
        ):
            runner.main(stop_event=None)

        logs = out.getvalue()
        self.assertIn("historical replay test #67 failed", logs)
        self.assertNotIn("live workspace already paused", logs)
        kinds = [call.args[0] for call in notify.call_args_list]
        self.assertIn("intent_unknown", kinds)

    def test_fomc_card_409_is_deduplicated_without_spam(self) -> None:
        news_service._INGESTED_FOMC_CARDS.clear()
        err_409 = urllib.error.HTTPError(
            url="http://core:8080/api/knowledge/cards",
            code=409,
            msg="Conflict",
            hdrs={},
            fp=io.BytesIO(b'{"error":"active knowledge card with same source_url"}'),
        )
        fake_client = mock.MagicMock()
        fake_client.record_macro_bias.return_value = {}
        fomc = {
            "available": True,
            "event_title": "Jan FOMC",
            "hold_prob": 0.8,
            "dovish_prob": 0.1,
            "hawkish_prob": 0.1,
            "rate_tilt": 0.0,
            "observed_at": "2026-12-24T12:00:00Z",
        }
        now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
        out = io.StringIO()
        with (
            mock.patch.object(news_service, "fetch_fomc_odds", return_value=fomc),
            mock.patch.object(news_service, "fetch_btc_derivatives", return_value=None),
            mock.patch.object(news_service, "fetch_headlines", return_value=[]),
            mock.patch.object(
                news_service, "current_vsi_regime", return_value=("USTEC", "normal")
            ),
            mock.patch.object(
                news_service.HybridKnowledgeStore, "ingest", side_effect=err_409
            ) as ingest,
            redirect_stdout(out),
        ):
            news_service.publish_macro_snapshots(fake_client, now_utc=now)
            news_service.publish_macro_snapshots(fake_client, now_utc=now)
        self.assertEqual(ingest.call_count, 1)
        self.assertNotIn("fomc card ingest skipped", out.getvalue())

    def test_runner_notifies_on_http200_unknown_and_logs_true_paused_workspace(
        self,
    ) -> None:
        now_i = int(time.time())
        last_ts = now_i - 60

        class BuyStrat:
            def signal(self, _bars):
                return 1

            def stop_distance(self, _bars):
                return 50.0

            def targets(self, _side, _entry, _dist):
                return (27860.0, 28010.0)

        out = io.StringIO()
        with (
            mock.patch.object(
                runner.core_client, "enqueue_notification", return_value={}
            ) as notify,
            mock.patch.object(
                runner.core_client, "record_copilot_signal", return_value={"id": 2}
            ),
            mock.patch.object(
                runner.core_client,
                "place",
                return_value={
                    "state": "unknown",
                    "reason": "bridge confirmation timed out",
                },
            ),
            mock.patch.object(
                runner.core_client,
                "state",
                return_value={
                    "halted": False,
                    "live_workspace_id": 67,
                    "open_positions": 0,
                    "equity": 4731.81,
                },
            ),
            mock.patch.object(
                runner.core_client, "workspace", return_value=_workspace()
            ),
            mock.patch.object(
                runner.core_client, "settings", return_value=_settings(allow_live=True)
            ),
            mock.patch.object(
                runner.core_client, "bars", return_value=_bars(last_ts, 60, 900)
            ),
            mock.patch.object(runner.core_client, "symbol", return_value=_symbol()),
            mock.patch.object(
                runner.core_client,
                "price",
                return_value={"bid": 27910.0, "ask": 27911.0},
            ),
            mock.patch.object(
                runner.core_client,
                "whatsapp_runtime",
                return_value={"verified": True, "lead_seconds": 0},
            ),
            mock.patch.object(runner.postmortem, "review", return_value=0),
            mock.patch.object(
                runner.rsi,
                "evaluate_rsi_trigger",
                return_value={
                    "pending": True,
                    "workspace_id": 67,
                    "workspace": {"id": 67, "paused": True},
                },
            ),
            mock.patch.object(runner, "make_strategy", return_value=BuyStrat()),
            mock.patch.object(runner, "_wait", return_value=True),
            redirect_stdout(out),
        ):
            runner.main(stop_event=None)

        logs = out.getvalue()
        self.assertIn("live workspace already paused", logs)
        kinds = [call.args[0] for call in notify.call_args_list]
        self.assertIn("intent_unknown", kinds)


if __name__ == "__main__":
    unittest.main()
