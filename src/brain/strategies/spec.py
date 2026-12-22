"""StrategySpec v2 parser and canonical schema normalization."""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class ExitSpec:
    atr_period: int = 14
    stop_atr: float = 1.5
    reward_ratio: float = 2.0
    be_trigger_r: float = 0.0  # move SL to entry when favorable excursion >= X*R
    trail_atr: float = 0.0  # trail SL by trail_atr * ATR when > 0
    exit_on_reverse: bool = True
    max_hold_bars: int = 0  # 0 = unlimited


@dataclass(frozen=True)
class RegimeFilterSpec:
    vsi_enabled: bool = False
    block_regimes: tuple[str, ...] = ("extreme_panic",)
    gap_breaker_atr: float = 3.0
    gap_freeze_bars: int = 3
    panic_decel_required: bool = False
    macro_bias_mode: str = "none"  # none | filter_opposing
    macro_bias_threshold: float = 0.45


@dataclass(frozen=True)
class StrategySpec:
    schema_version: int
    family: str
    entry: dict
    regime_filter: RegimeFilterSpec
    exit: ExitSpec
    max_trades_per_day: int = 0


def _section(params: dict, key: str) -> dict:
    raw = params.get(key)
    return raw if isinstance(raw, dict) else {}


def _float(source: dict, fallback: dict, key: str, default: float) -> float:
    if key in source and source[key] is not None:
        return float(source[key])
    if key in fallback and fallback[key] is not None:
        return float(fallback[key])
    return default


def _int(source: dict, fallback: dict, key: str, default: int) -> int:
    return round(_float(source, fallback, key, float(default)))


def _bool(source: dict, fallback: dict, key: str, default: bool) -> bool:
    if key in source and source[key] is not None:
        return bool(source[key])
    if key in fallback and fallback[key] is not None:
        return bool(fallback[key])
    return default


def _max_trades_per_day(raw: dict) -> int:
    found = False
    value = None
    if "max_trades_per_day" in raw:
        value, found = raw["max_trades_per_day"], True
    else:
        for section in ("entry", "execution"):
            nested = raw.get(section)
            if isinstance(nested, dict) and "max_trades_per_day" in nested:
                value, found = nested["max_trades_per_day"], True
                break
    if not found or value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("strategy: max_trades_per_day must be an integer 0..20")
    number = float(value)
    if not math.isfinite(number) or number != int(number) or number < 0 or number > 20:
        raise ValueError("strategy: max_trades_per_day must be an integer 0..20")
    return int(number)


def parse_strategy_spec(
    params: dict | None, family: str = "donchian-breakout"
) -> StrategySpec:
    """Normalize both v1 flat params and v2 nested specs into one StrategySpec."""
    raw = params or {}
    schema_version = int(
        raw.get("schema_version") or (2 if "entry" in raw or "exit" in raw else 1)
    )
    entry = dict(_section(raw, "entry")) if schema_version >= 2 else dict(raw)
    if schema_version >= 2:
        # Allow top-level overrides for convenience while keeping nested entry authoritative
        for k, v in raw.items():
            if (
                k not in ("schema_version", "family", "entry", "regime_filter", "exit")
                and k not in entry
            ):
                entry[k] = v

    rf_raw = _section(raw, "regime_filter")
    ex_raw = _section(raw, "exit")

    default_rr = 1.0 if family in ("mean-reversion", "scalp-momentum") else 2.0
    default_stop = 1.0 if family == "scalp-momentum" else 1.5

    block_raw = rf_raw.get("block_regimes", raw.get("block_regimes"))
    if isinstance(block_raw, (list, tuple)):
        block_regimes = tuple(str(x) for x in block_raw)
    else:
        block_regimes = ("extreme_panic",)

    regime_filter = RegimeFilterSpec(
        vsi_enabled=_bool(rf_raw, raw, "vsi_enabled", family == "dv-zscore-regime"),
        block_regimes=block_regimes,
        gap_breaker_atr=_float(rf_raw, raw, "gap_breaker_atr", 3.0),
        gap_freeze_bars=_int(rf_raw, raw, "gap_freeze_bars", 3),
        panic_decel_required=_bool(
            rf_raw, raw, "panic_decel_required", family == "dv-zscore-regime"
        ),
        macro_bias_mode=str(
            rf_raw.get("macro_bias_mode", raw.get("macro_bias_mode", "none"))
        ),
        macro_bias_threshold=_float(rf_raw, raw, "macro_bias_threshold", 0.45),
    )

    exit_spec = ExitSpec(
        atr_period=max(2, _int(ex_raw, raw, "atr_period", 14)),
        stop_atr=max(0.1, _float(ex_raw, raw, "stop_atr", default_stop)),
        reward_ratio=max(0.5, _float(ex_raw, raw, "reward_ratio", default_rr)),
        be_trigger_r=max(0.0, _float(ex_raw, raw, "be_trigger_r", 0.0)),
        trail_atr=max(0.0, _float(ex_raw, raw, "trail_atr", 0.0)),
        exit_on_reverse=_bool(ex_raw, raw, "exit_on_reverse", True),
        max_hold_bars=max(0, _int(ex_raw, raw, "max_hold_bars", 0)),
    )

    return StrategySpec(
        schema_version=schema_version,
        family=family,
        entry=entry,
        regime_filter=regime_filter,
        exit=exit_spec,
        max_trades_per_day=_max_trades_per_day(raw),
    )
