"""Structured Macro Bias Engine and non-forward-filled UTC bar alignment."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

SUPPORTED_INSTRUMENTS = ("BTCUSD", "USTEC", "XAUUSD")
MACRO_MIN_CONFIDENCE = 0.35


def macro_opposes(
    signal: int,
    snapshot: dict | None,
    threshold: float,
    *,
    min_confidence: float = MACRO_MIN_CONFIDENCE,
    stale_blocks: bool = True,
) -> bool:
    if signal not in (1, -1):
        return False
    if not isinstance(snapshot, dict) or not snapshot:
        return stale_blocks
    if snapshot.get("stale"):
        return stale_blocks
    try:
        conf = float(snapshot.get("confidence") or 0.0)
        bias = float(snapshot.get("directional_bias") or 0.0)
        threshold_value = float(threshold)
    except (TypeError, ValueError, OverflowError):
        return stale_blocks
    if not (
        math.isfinite(conf) and math.isfinite(bias) and math.isfinite(threshold_value)
    ):
        return stale_blocks
    if conf < min_confidence:
        return False
    if signal == 1 and bias <= -abs(threshold_value):
        return True
    return signal == -1 and bias >= abs(threshold_value)


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def build_macro_bias(
    instrument: str,
    fomc: dict | None = None,
    derivatives: dict | None = None,
    vsi_regime: str = "normal",
    headline_bias: float | None = None,
    evidence_card_ids: list[str] | None = None,
    now_utc: datetime | None = None,
    ttl_hours: float = 4.0,
) -> dict:
    """Synthesize a deterministic, auditable MacroBiasSnapshot for a USD pair.

    Never invents confidence when feeds are missing: confidence scales with
    available verified sources and explicitly documents any coverage gaps.
    """
    inst = instrument.upper()
    if inst not in SUPPORTED_INSTRUMENTS:
        raise ValueError(f"macro: unsupported instrument {instrument!r}")

    now = (now_utc or datetime.now(UTC)).astimezone(UTC)
    valid_until = now + timedelta(hours=max(0.25, ttl_hours))

    weighted_sum = 0.0
    total_weight = 0.0
    rationale_parts: list[str] = []

    # 1. Polymarket FOMC liquidity tilt (applies to BTCUSD, USTEC, XAUUSD)
    if fomc and fomc.get("available") and not fomc.get("stale"):
        tilt = float(fomc.get("rate_tilt", 0.0))
        w = 0.45 if inst in ("USTEC", "XAUUSD") else 0.35
        weighted_sum += w * _clamp(tilt, -1.0, 1.0)
        total_weight += w
        rationale_parts.append(
            f"FOMC tilt={tilt:+.2f} (dovish={fomc.get('dovish_prob', 0):.2f}, hold={fomc.get('hold_prob', 0):.2f})"
        )

    # 2. Crypto derivatives positioning (BTCUSD only)
    crowding_regime = "balanced"
    if inst == "BTCUSD" and derivatives and derivatives.get("available"):
        crowding_regime = str(derivatives.get("crowding_regime") or "balanced")
        taker = derivatives.get("taker_ratio")
        score = float(derivatives.get("crowding_score", 0.0))
        # Extreme crowding applies a contrarian squeeze-risk dampener
        if crowding_regime == "crowded_long":
            deriv_signal = -0.35
        elif crowding_regime == "crowded_short":
            deriv_signal = 0.35
        else:
            deriv_signal = _clamp(
                (float(taker) - 1.0) / 0.35 if taker is not None else score * 0.5,
                -1.0,
                1.0,
            )
        w = 0.45
        weighted_sum += w * deriv_signal
        total_weight += w
        rationale_parts.append(f"BTC deriv regime={crowding_regime} score={score:+.2f}")

    # 3. Advisory headlines / curated card sentiment (low weight, never dominant)
    if headline_bias is not None and abs(headline_bias) > 1e-6:
        w = 0.20
        weighted_sum += w * _clamp(float(headline_bias), -1.0, 1.0)
        total_weight += w
        rationale_parts.append(f"headlines={headline_bias:+.2f}")

    if total_weight <= 0.0:
        directional_bias = 0.0
        confidence = 0.0
        regime = "unknown"
    else:
        directional_bias = round(_clamp(weighted_sum / total_weight, -1.0, 1.0), 4)
        confidence = round(_clamp(total_weight, 0.0, 1.0), 4)
        if vsi_regime == "extreme_panic":
            regime = "event_shock"
        elif inst == "BTCUSD" and crowding_regime in ("crowded_long", "crowded_short"):
            regime = crowding_regime
        elif directional_bias >= 0.25:
            regime = "risk_on"
        elif directional_bias <= -0.25:
            regime = "risk_off"
        else:
            regime = "range_bound"

    return {
        "instrument": inst,
        "directional_bias": directional_bias,
        "regime": regime,
        "vsi_regime": vsi_regime,
        "confidence": confidence,
        "fomc_implied": fomc or {},
        "derivatives": derivatives or {},
        "evidence_card_ids": list(evidence_card_ids or []),
        "rationale": "; ".join(rationale_parts)
        if rationale_parts
        else "no fresh macro feeds",
        "computed_at": now.isoformat().replace("+00:00", "Z"),
        "valid_until": valid_until.isoformat().replace("+00:00", "Z"),
    }


def _to_unix_ts(value: str | float) -> int:
    if isinstance(value, (int, float)):
        return int(value)
    return int(datetime.fromisoformat(value).astimezone(UTC).timestamp())


def align_macro_to_bars(bars: Sequence, snapshots: Sequence[dict]) -> list[dict | None]:
    """Attach macro snapshots to intraday bars WITHOUT lookahead or stale forward-fill.

    Each bar receives the latest snapshot satisfying:
        snapshot.computed_at <= bar.ts < snapshot.valid_until
    Bars outside any snapshot's explicit validity window receive None.
    """
    parsed: list[tuple[int, int, dict]] = []
    for snap in snapshots:
        start_ts = _to_unix_ts(snap["computed_at"])
        end_ts = _to_unix_ts(snap["valid_until"])
        if end_ts > start_ts:
            parsed.append((start_ts, end_ts, snap))
    parsed.sort(key=lambda item: item[0])

    aligned: list[dict | None] = []
    for bar in bars:
        ts = int(bar.ts)
        match: dict | None = None
        for start_ts, end_ts, snap in parsed:
            if start_ts > ts:
                break
            if start_ts <= ts < end_ts:
                match = snap
        aligned.append(match)
    return aligned


def macro_series_for_bars(
    bars: Sequence,
    snapshots: Sequence[dict] | None,
    mode: str,
    *,
    required_start_ts: int | None = None,
) -> tuple[list[dict | None] | None, str]:
    if mode != "filter_opposing":
        return None, ""
    error = "macro_history_missing_for_filter_opposing"
    if not snapshots:
        return None, error
    try:
        aligned = align_macro_to_bars(bars, snapshots)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None, "macro_history_invalid_for_filter_opposing"
    required = [
        index
        for index, bar in enumerate(bars)
        if required_start_ts is None or int(bar.ts) > int(required_start_ts)
    ]
    if not required:
        required = list(range(len(bars)))
    if any(aligned[index] is None for index in required):
        return None, "macro_history_partial_for_filter_opposing"
    return aligned, ""
