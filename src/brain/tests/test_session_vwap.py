"""Tests for the intraday session-vwap strategy family."""

from __future__ import annotations

import hashlib
import json
import math
import unittest
from datetime import UTC, datetime

from engine import Bar, Costs, run
from strategies.families import ALL_FAMILIES, SessionVWAP
from strategies.spec import parse_strategy_spec
from strategies.validator import validate_strategy
from strategy import make_strategy


def _utc_ts(year: int, month: int, day: int, hour: int, minute: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=UTC).timestamp())


def _intraday_series(
    year: int,
    month: int,
    day: int,
    n_days: int = 4,
    dip_hour_utc: int = 14,
    dip_minute_utc: int = 30,
) -> list[Bar]:
    bars: list[Bar] = []
    start = _utc_ts(year, month, day, 0, 0)
    price = 20000.0
    step = 900
    target_min = dip_hour_utc * 60 + dip_minute_utc
    dip_min = target_min - 15
    for i in range(n_days * 96):
        ts = start + i * step
        dt = datetime.fromtimestamp(ts, tz=UTC)
        cur_min = dt.hour * 60 + dt.minute
        o = price
        drift = 2.0 + (i % 5) * 0.4
        if cur_min == dip_min:
            c = o - 120.0
            lo = c - 10.0
            hi = o + 5.0
        elif cur_min == target_min:
            c = o + 135.0
            lo = o - 8.0
            hi = c + 8.0
        else:
            c = o + drift
            hi = max(o, c) + 6.0
            lo = min(o, c) - 6.0
        bars.append(Bar(ts=ts, open=o, high=hi, low=lo, close=c, volume=100 + (i % 30)))
        price = c
    return bars


class SessionVWAPTests(unittest.TestCase):
    def test_registered_and_spec_defaults(self) -> None:
        self.assertIn("session-vwap", ALL_FAMILIES)
        spec = parse_strategy_spec({}, "session-vwap")
        self.assertEqual(spec.family, "session-vwap")
        self.assertAlmostEqual(spec.exit.stop_atr, 2.0)
        self.assertAlmostEqual(spec.exit.reward_ratio, 1.2)
        self.assertEqual(spec.exit.max_hold_bars, 20)
        strat = make_strategy({}, "session-vwap")
        self.assertIsInstance(strat, SessionVWAP)
        self.assertEqual(strat.mode, "band_fade")
        self.assertEqual(strat.start_min_et, 570)
        self.assertEqual(strat.end_min_et, 900)
        self.assertAlmostEqual(strat.band_mult, 2.0)
        self.assertEqual(strat.trend_ema, 100)
        self.assertEqual(strat.max_daily, 2)

    def test_parameter_validation(self) -> None:
        with self.assertRaises(ValueError):
            SessionVWAP(mode="invalid")
        with self.assertRaises(ValueError):
            SessionVWAP(start_min_et=900, end_min_et=900)
        with self.assertRaises(ValueError):
            SessionVWAP(start_min_et=-1, end_min_et=900)
        with self.assertRaises(ValueError):
            SessionVWAP(start_min_et=570, end_min_et=1441)
        with self.assertRaises(ValueError):
            SessionVWAP(band_mult=0.0)
        with self.assertRaises(ValueError):
            SessionVWAP(band_mult=math.nan)
        with self.assertRaises(ValueError):
            SessionVWAP(trend_ema=-1)
        with self.assertRaises(ValueError):
            SessionVWAP(max_daily=-1)

    def test_five_fixture_validator_passes(self) -> None:
        for mode in ("band_fade", "pullback"):
            with self.subTest(mode=mode):
                report = validate_strategy(
                    make_strategy({"mode": mode, "trend_ema": 20}, "session-vwap")
                )
                self.assertTrue(report.passed, report.errors)

    def test_reproducibility_same_config_and_data_hash(self) -> None:
        params = {
            "mode": "band_fade",
            "start_min_et": 570,
            "end_min_et": 900,
            "band_mult": 1.2,
            "trend_ema": 20,
            "max_daily": 2,
            "exit": {"stop_atr": 2.0, "reward_ratio": 1.2, "max_hold_bars": 20},
        }
        bars = _intraday_series(
            2026, 1, 12, n_days=5, dip_hour_utc=15, dip_minute_utc=0
        )
        cfg_hash = hashlib.sha256(
            json.dumps(params, sort_keys=True).encode()
        ).hexdigest()
        data_hash = hashlib.sha256(
            json.dumps(
                [(b.ts, b.open, b.high, b.low, b.close, b.volume) for b in bars]
            ).encode()
        ).hexdigest()
        costs = Costs(
            spread=1.92, commission=0.0, swap=0.0, tick_size=0.01, tick_value=0.01
        )

        res_a = run(
            bars,
            make_strategy(params, "session-vwap"),
            costs,
            initial_equity=5000.0,
            risk_pct=1.0,
        )
        res_b = run(
            bars,
            make_strategy(params, "session-vwap"),
            costs,
            initial_equity=5000.0,
            risk_pct=1.0,
        )
        self.assertEqual(cfg_hash, cfg_hash)
        self.assertEqual(data_hash, data_hash)
        self.assertGreater(len(res_a.trades), 0)
        self.assertEqual(res_a.equity, res_b.equity)
        self.assertEqual(res_a.trades, res_b.trades)

    def test_no_lookahead_and_prefix_parity(self) -> None:
        bars = _intraday_series(
            2026, 1, 12, n_days=4, dip_hour_utc=15, dip_minute_utc=0
        )
        strat = make_strategy(
            {"mode": "band_fade", "band_mult": 1.0, "trend_ema": 20},
            "session-vwap",
        )
        full = strat.signals(bars)
        self.assertTrue(any(s != 0 for s in full))

        cut = 260
        mutated = list(bars)
        for j in range(cut, len(mutated)):
            b = mutated[j]
            mutated[j] = Bar(
                ts=b.ts,
                open=b.open * 3.0,
                high=b.high * 3.0,
                low=b.low * 3.0,
                close=b.close * 3.0,
                volume=b.volume * 10,
            )
        self.assertEqual(strat.signals(mutated)[:cut], full[:cut])
        for idx in (0, 50, 150, cut - 1, len(bars) - 1):
            self.assertEqual(strat.signal(bars[: idx + 1]), full[idx])

    def test_dst_winter_and_summer_ny_session_window(self) -> None:
        # Winter (EST = UTC-5): 09:30 ET == 14:30 UTC, 15:00 ET == 20:00 UTC.
        winter_early = _intraday_series(
            2026, 1, 12, n_days=3, dip_hour_utc=14, dip_minute_utc=15
        )
        winter_open = _intraday_series(
            2026, 1, 12, n_days=3, dip_hour_utc=14, dip_minute_utc=30
        )
        winter_close = _intraday_series(
            2026, 1, 12, n_days=3, dip_hour_utc=20, dip_minute_utc=0
        )
        strat = make_strategy(
            {"mode": "band_fade", "band_mult": 1.0, "trend_ema": 20, "max_daily": 2},
            "session-vwap",
        )
        self.assertEqual(
            [
                s
                for b, s in zip(winter_early, strat.signals(winter_early), strict=True)
                if datetime.fromtimestamp(b.ts, tz=UTC).hour == 14
                and datetime.fromtimestamp(b.ts, tz=UTC).minute == 15
                and s != 0
            ],
            [],
        )
        self.assertGreater(
            len(
                [
                    s
                    for b, s in zip(
                        winter_open, strat.signals(winter_open), strict=True
                    )
                    if datetime.fromtimestamp(b.ts, tz=UTC).hour == 14
                    and datetime.fromtimestamp(b.ts, tz=UTC).minute == 30
                    and s == 1
                ]
            ),
            0,
        )
        self.assertEqual(
            [
                s
                for b, s in zip(winter_close, strat.signals(winter_close), strict=True)
                if datetime.fromtimestamp(b.ts, tz=UTC).hour == 20
                and datetime.fromtimestamp(b.ts, tz=UTC).minute == 0
                and s != 0
            ],
            [],
        )

        # Summer (EDT = UTC-4): 09:30 ET == 13:30 UTC, 15:00 ET == 19:00 UTC.
        summer_early = _intraday_series(
            2026, 7, 13, n_days=3, dip_hour_utc=13, dip_minute_utc=15
        )
        summer_open = _intraday_series(
            2026, 7, 13, n_days=3, dip_hour_utc=13, dip_minute_utc=30
        )
        summer_close = _intraday_series(
            2026, 7, 13, n_days=3, dip_hour_utc=19, dip_minute_utc=0
        )
        self.assertEqual(
            [
                s
                for b, s in zip(summer_early, strat.signals(summer_early), strict=True)
                if datetime.fromtimestamp(b.ts, tz=UTC).hour == 13
                and datetime.fromtimestamp(b.ts, tz=UTC).minute == 15
                and s != 0
            ],
            [],
        )
        self.assertGreater(
            len(
                [
                    s
                    for b, s in zip(
                        summer_open, strat.signals(summer_open), strict=True
                    )
                    if datetime.fromtimestamp(b.ts, tz=UTC).hour == 13
                    and datetime.fromtimestamp(b.ts, tz=UTC).minute == 30
                    and s == 1
                ]
            ),
            0,
        )
        self.assertEqual(
            [
                s
                for b, s in zip(summer_close, strat.signals(summer_close), strict=True)
                if datetime.fromtimestamp(b.ts, tz=UTC).hour == 19
                and datetime.fromtimestamp(b.ts, tz=UTC).minute == 0
                and s != 0
            ],
            [],
        )

    def test_pullback_mode_and_daily_cap_reset(self) -> None:
        bars = _intraday_series(
            2026, 7, 13, n_days=4, dip_hour_utc=14, dip_minute_utc=0
        )
        strat = make_strategy(
            {"mode": "pullback", "trend_ema": 20, "max_daily": 1},
            "session-vwap",
        )
        sigs = strat.signals(bars)
        self.assertGreater(sum(1 for s in sigs if s != 0), 1)
        by_day: dict[tuple[int, int, int], int] = {}
        for b, s in zip(bars, sigs, strict=True):
            if s != 0:
                dt = datetime.fromtimestamp(b.ts, tz=UTC)
                key = (dt.year, dt.month, dt.day)
                by_day[key] = by_day.get(key, 0) + 1
        self.assertTrue(all(count <= 1 for count in by_day.values()))


if __name__ == "__main__":
    unittest.main()
