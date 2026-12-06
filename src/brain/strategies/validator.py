"""Sandboxed 5-fixture deterministic validator for candidate strategies.

Adapted from DSH's synthetic-fixture validation pattern: before any RSI
candidate enters Walk-Forward backtesting or draft creation, it must survive
uptrend, downtrend, flat, gap-shock, and short-warmup fixtures with finite
outputs, bounded runtime, and zero lookahead leakage.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

from engine import Bar


@dataclass(frozen=True)
class ValidationReport:
    passed: bool
    errors: list[str] = field(default_factory=list)
    elapsed_ms: float = 0.0
    signals_by_fixture: dict[str, int] = field(default_factory=dict)


def synthetic_fixtures() -> dict[str, list[Bar]]:
    """Return 5 deterministic OHLCV fixtures covering edge market regimes."""
    step = 900

    # 1. Uptrend with periodic pullbacks
    uptrend: list[Bar] = []
    price = 1000.0
    for i in range(220):
        delta = -3.0 if (i % 17 in (13, 14)) else 2.2
        o = price
        c = max(1.0, o + delta)
        h = max(o, c) + 2.5
        lo = min(o, c) - 2.5
        uptrend.append(
            Bar(ts=i * step, open=o, high=h, low=lo, close=c, volume=100 + (i % 50))
        )
        price = c

    # 2. Downtrend with periodic relief bounces
    downtrend: list[Bar] = []
    price = 2000.0
    for i in range(220):
        delta = 3.0 if (i % 19 in (14, 15)) else -2.2
        o = price
        c = max(10.0, o + delta)
        h = max(o, c) + 2.5
        lo = min(o, c) - 2.5
        downtrend.append(
            Bar(ts=i * step, open=o, high=h, low=lo, close=c, volume=100 + (i % 40))
        )
        price = c

    # 3. Flat / dead market (must never divide by zero or emit NaN)
    flat = [
        Bar(ts=i * step, open=500.0, high=500.0, low=500.0, close=500.0, volume=0)
        for i in range(220)
    ]

    # 4. Sudden 6-ATR gap shock at bar 150
    gap: list[Bar] = []
    price = 1000.0
    for i in range(220):
        if i == 150:
            price -= 60.0
        o = price
        c = o + (1.0 if i % 2 == 0 else -1.0)
        gap.append(
            Bar(
                ts=i * step,
                open=o,
                high=max(o, c) + 2.0,
                low=min(o, c) - 2.0,
                close=c,
                volume=200,
            )
        )
        price = c

    # 5. Short insufficient warmup series (5 bars is below every valid strategy's warmup)
    short = uptrend[:5]

    return {
        "uptrend": uptrend,
        "downtrend": downtrend,
        "flat": flat,
        "gap": gap,
        "short": short,
    }


def validate_strategy(strategy, timeout_seconds: float = 2.0) -> ValidationReport:
    """Validate strategy invariants across all 5 synthetic fixtures."""
    started = time.perf_counter()
    errors: list[str] = []
    signals_by_fixture: dict[str, int] = {}
    fixtures = synthetic_fixtures()

    for name, bars in fixtures.items():
        sig_count = 0
        try:
            # Evaluate on a strided sample + final bars to keep validation crisp
            sample_indices = list(range(0, len(bars), 5))
            if len(bars) - 1 not in sample_indices:
                sample_indices.append(len(bars) - 1)
            for idx in sample_indices:
                if time.perf_counter() - started > timeout_seconds:
                    errors.append(f"{name}: exceeded timeout {timeout_seconds}s")
                    return ValidationReport(
                        passed=False,
                        errors=errors,
                        elapsed_ms=(time.perf_counter() - started) * 1000.0,
                        signals_by_fixture=signals_by_fixture,
                    )
                prefix = bars[: idx + 1]
                sig = strategy.signal(prefix)
                if sig not in (-1, 0, 1):
                    errors.append(f"{name}[{idx}]: invalid signal {sig!r}")
                    break
                sd = strategy.stop_distance(prefix)
                if not isinstance(sd, (int, float)) or not math.isfinite(sd) or sd < 0:
                    errors.append(f"{name}[{idx}]: invalid stop_distance {sd!r}")
                    break
                if sig != 0 and sd <= 0:
                    errors.append(
                        f"{name}[{idx}]: signal {sig} emitted with non-positive stop_distance"
                    )
                    break
                if sig != 0:
                    sig_count += 1
            if name == "short" and sig_count > 0:
                errors.append("short: emitted signal during insufficient warmup")
            if name == "flat" and sig_count > 0:
                errors.append("flat: emitted signal on zero-variance flat series")
        except (
            ValueError,
            TypeError,
            ZeroDivisionError,
            IndexError,
            ArithmeticError,
        ) as exc:
            errors.append(f"{name}: raised {type(exc).__name__}: {exc}")
        signals_by_fixture[name] = sig_count

    # Strict zero-lookahead check: if strategy supports vectorized signals(), verify
    # mutating bars[cut:] never alters signals[:cut]; also verify prefix invariance.
    if not errors:
        up = fixtures["uptrend"]
        cut = 160
        mutated = list(up)
        for j in range(cut, len(mutated)):
            b = mutated[j]
            mutated[j] = Bar(
                ts=b.ts,
                open=b.open * 10.0,
                high=b.high * 10.0,
                low=b.low * 10.0,
                close=b.close * 10.0,
                volume=b.volume,
            )
        if hasattr(strategy, "signals"):
            s_orig = strategy.signals(up)[:cut]
            s_mut = strategy.signals(mutated)[:cut]
            if s_orig != s_mut:
                errors.append(
                    "lookahead: vectorized signals[:cut] changed when future bars mutated"
                )
        prefix = up[:cut]
        sig_before = strategy.signal(prefix)
        sd_before = strategy.stop_distance(prefix)
        sig_after = strategy.signal(mutated[:cut])
        sd_after = strategy.stop_distance(mutated[:cut])
        if sig_before != sig_after or abs(sd_before - sd_after) > 1e-12:
            errors.append(
                "lookahead: signal or stop_distance changed when future bars mutated"
            )

    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return ValidationReport(
        passed=len(errors) == 0,
        errors=errors,
        elapsed_ms=round(elapsed_ms, 2),
        signals_by_fixture=signals_by_fixture,
    )
