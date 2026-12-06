"""Unit tests for Macro Bias Engine: Polymarket FOMC, BTC derivatives, UTC alignment."""

from __future__ import annotations

import gzip
import json
import unittest
from datetime import UTC, datetime

from engine import Bar
from macro import (
    align_macro_to_bars,
    build_macro_bias,
    evaluate_positioning,
    parse_fomc_events,
)
from macro.polymarket import decode_gamma_body


class MacroTests(unittest.TestCase):
    def test_polymarket_fomc_buckets_and_delta_omission(self) -> None:
        events = [
            {
                "title": "Fed interest rate decision in December?",
                "endDate": "2026-12-18T19:00:00Z",
                "markets": [
                    {
                        "groupItemTitle": "Fed decreases rates by 25 bps",
                        "outcomePrices": '["0.65","0.35"]',
                    },
                    {"groupItemTitle": "No change", "outcomePrices": '["0.30","0.70"]'},
                    {
                        "groupItemTitle": "Fed increases rates by 25 bps",
                        "outcomePrices": '["0.05","0.95"]',
                    },
                ],
            }
        ]
        # First reading without prior snapshot MUST omit delta_vs_prev (never fake 0.0)
        first = parse_fomc_events(events, prev_snapshot=None)
        self.assertTrue(first["available"])
        self.assertNotIn("delta_vs_prev", first)
        self.assertAlmostEqual(first["dovish_prob"], 0.65, places=4)
        self.assertAlmostEqual(first["hold_prob"], 0.30, places=4)
        self.assertAlmostEqual(first["rate_tilt"], 0.60, places=4)

        # Second reading with prior snapshot computes exact delta
        events[0]["markets"][0]["outcomePrices"] = '["0.75","0.25"]'
        second = parse_fomc_events(events, prev_snapshot=first)
        self.assertIn("delta_vs_prev", second)
        self.assertAlmostEqual(second["delta_vs_prev"]["dec_25"], 0.10, places=4)

    def test_btc_derivatives_crowding_regimes(self) -> None:
        crowded_long = evaluate_positioning(
            funding_rate=0.0008, ls_ratio=1.9, whale_ls_ratio=1.7, taker_ratio=1.25
        )
        self.assertEqual(crowded_long["crowding_regime"], "crowded_long")
        self.assertGreater(crowded_long["crowding_score"], 0.55)

        crowded_short = evaluate_positioning(
            funding_rate=-0.0005, ls_ratio=0.5, whale_ls_ratio=0.6, taker_ratio=0.7
        )
        self.assertEqual(crowded_short["crowding_regime"], "crowded_short")

        empty = evaluate_positioning(coverage_gaps=["timeout"])
        self.assertFalse(empty["available"])
        self.assertEqual(empty["crowding_regime"], "unknown")
        self.assertEqual(empty["coverage_gaps"], ["timeout"])

    def test_build_macro_bias_for_usd_pairs_and_degradation(self) -> None:
        now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
        # No feeds -> confidence 0, regime unknown (never invents confidence)
        empty = build_macro_bias("BTCUSD", now_utc=now)
        self.assertEqual(empty["confidence"], 0.0)
        self.assertEqual(empty["regime"], "unknown")

        # Dovish FOMC -> positive bias for USTEC and XAUUSD
        fomc = {
            "available": True,
            "stale": False,
            "rate_tilt": 0.6,
            "dovish_prob": 0.65,
            "hold_prob": 0.30,
        }
        ustec = build_macro_bias("USTEC", fomc=fomc, now_utc=now)
        self.assertGreater(ustec["directional_bias"], 0.25)
        self.assertEqual(ustec["regime"], "risk_on")

        # Stale FOMC is ignored
        stale_fomc = dict(fomc, stale=True)
        xau_stale = build_macro_bias("XAUUSD", fomc=stale_fomc, now_utc=now)
        self.assertEqual(xau_stale["confidence"], 0.0)

        # BTCUSD crowded_long flags crowded_long regime even with dovish FOMC
        deriv = {
            "available": True,
            "crowding_regime": "crowded_long",
            "crowding_score": 0.8,
        }
        btc = build_macro_bias("BTCUSD", fomc=fomc, derivatives=deriv, now_utc=now)
        self.assertEqual(btc["regime"], "crowded_long")

    def test_align_macro_to_bars_no_lookahead_and_no_stale_forward_fill(self) -> None:
        t0 = 1_700_000_000
        snap = {
            "computed_at": t0 + 1000,
            "valid_until": t0 + 3000,
            "directional_bias": 0.5,
        }
        bars = [
            Bar(
                t0 + 500, 100, 101, 99, 100
            ),  # before computed_at -> None (no lookahead!)
            Bar(t0 + 1000, 100, 101, 99, 100),  # exact start -> attached
            Bar(t0 + 2500, 100, 101, 99, 100),  # inside window -> attached
            Bar(
                t0 + 3000, 100, 101, 99, 100
            ),  # at expiry -> None (no stale forward-fill!)
            Bar(t0 + 4000, 100, 101, 99, 100),  # after expiry -> None
        ]
        aligned = align_macro_to_bars(bars, [snap])
        self.assertIsNone(aligned[0])
        self.assertEqual(aligned[1], snap)
        self.assertEqual(aligned[2], snap)
        self.assertIsNone(aligned[3])
        self.assertIsNone(aligned[4])

    def test_decode_gamma_body_handles_gzip_and_plain_json(self) -> None:
        raw_list = [{"title": "Fed interest rate decision?"}]
        plain = json.dumps(raw_list).encode()
        compressed = gzip.compress(plain)
        self.assertEqual(decode_gamma_body(plain, ""), raw_list)
        self.assertEqual(decode_gamma_body(compressed, "gzip"), raw_list)
        # Also auto-detects gzip magic bytes even if header stripped
        self.assertEqual(decode_gamma_body(compressed, ""), raw_list)

    def test_polymarket_live_series35_labels_and_noise_rejection(self) -> None:
        events = [
            {
                "title": "How many Fed rate cuts in 2026?",
                "endDate": "2026-12-09T00:00:00Z",
                "closed": False,
                "markets": [
                    {"groupItemTitle": "0 (0 bps)", "outcomePrices": '["0.99","0.01"]'}
                ],
            },
            {
                "title": "Fed Decision in December?",
                "endDate": "2026-12-10T04:59:00Z",
                "closed": False,
                "markets": [
                    {
                        "groupItemTitle": "50+ bps decrease",
                        "outcomePrices": '["0.0005","0.9995"]',
                    },
                    {
                        "groupItemTitle": "25 bps decrease",
                        "outcomePrices": '["0.0015","0.9985"]',
                    },
                    {
                        "groupItemTitle": "No change",
                        "outcomePrices": '["0.0145","0.9855"]',
                    },
                    {
                        "groupItemTitle": "25 bps increase",
                        "outcomePrices": '["0.9685","0.0315"]',
                    },
                    {
                        "groupItemTitle": "50+ bps increase",
                        "outcomePrices": '["0.0115","0.9885"]',
                    },
                ],
            },
        ]
        parsed = parse_fomc_events(events)
        self.assertTrue(parsed["available"])
        self.assertEqual(parsed["event_title"], "Fed Decision in December?")
        self.assertAlmostEqual(parsed["hawkish_prob"], 0.98, places=4)
        self.assertAlmostEqual(parsed["dovish_prob"], 0.002, places=4)
        self.assertAlmostEqual(parsed["rate_tilt"], -0.978, places=4)


if __name__ == "__main__":
    unittest.main()
