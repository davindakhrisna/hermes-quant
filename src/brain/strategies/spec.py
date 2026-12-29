"""StrategySpec v2 parser and canonical schema normalization."""

from __future__ import annotations

import math
from dataclasses import dataclass

VALID_VSI_REGIMES = ("low_vol_freeze", "normal", "overheated", "extreme_panic")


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


def _finite_number(value, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"strategy: {label} must be a number")
    try:
        number = float(value)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"strategy: {label} must be finite") from exc
    if not math.isfinite(number):
        raise ValueError(f"strategy: {label} must be finite")
    return number


def _validate_numeric_tree(value, label: str = "params") -> None:
    if value is None or isinstance(value, (bool, str)):
        return
    if isinstance(value, (int, float)):
        _finite_number(value, label)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _validate_numeric_tree(item, f"{label}.{key}")
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _validate_numeric_tree(item, f"{label}[{index}]")


def _float(source: dict, fallback: dict, key: str, default: float) -> float:
    if key in source and source[key] is not None:
        return _finite_number(source[key], key)
    if key in fallback and fallback[key] is not None:
        return _finite_number(fallback[key], key)
    return default


def _int(source: dict, fallback: dict, key: str, default: int) -> int:
    number = _float(source, fallback, key, float(default))
    if number != math.trunc(number):
        raise ValueError(f"strategy: {key} must be an integer")
    return int(number)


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
    if params is not None and not isinstance(params, dict):
        raise TypeError("strategy: params must be an object")
    raw = params or {}
    _validate_numeric_tree(raw)
    for section_key in ("entry", "exit", "regime_filter"):
        if (
            section_key in raw
            and raw[section_key] is not None
            and not isinstance(raw[section_key], dict)
        ):
            raise TypeError(f"strategy: {section_key} must be an object")
    raw_schema = raw.get("schema_version")
    if raw_schema is None or raw_schema == "":
        schema_version = 2 if "entry" in raw or "exit" in raw else 1
    else:
        schema_version = _finite_number(raw_schema, "schema_version")
        if schema_version != math.trunc(schema_version):
            raise ValueError("strategy: schema_version must be an integer")
        schema_version = int(schema_version)
    if schema_version not in (1, 2):
        raise ValueError("strategy: schema_version must be 1 or 2")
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

    default_rr = (
        1.0
        if family in ("mean-reversion", "scalp-momentum")
        else (1.2 if family == "session-vwap" else 2.0)
    )
    default_stop = (
        1.0
        if family == "scalp-momentum"
        else (2.0 if family == "session-vwap" else 1.5)
    )
    default_max_hold = 20 if family == "session-vwap" else 0

    block_raw = rf_raw.get("block_regimes", raw.get("block_regimes"))
    if block_raw is None:
        block_regimes = ("extreme_panic",)
    elif isinstance(block_raw, (list, tuple)):
        block_regimes = tuple(str(x).strip() for x in block_raw)
        unknown_regimes = [
            regime for regime in block_regimes if regime not in VALID_VSI_REGIMES
        ]
        if unknown_regimes:
            raise ValueError(
                f"strategy: unknown block_regimes {unknown_regimes!r}; "
                f"expected values from {VALID_VSI_REGIMES}"
            )
    else:
        raise TypeError("strategy: block_regimes must be a list")

    gap_breaker_atr = _float(rf_raw, raw, "gap_breaker_atr", 3.0)
    if gap_breaker_atr < 0:
        raise ValueError("strategy: gap_breaker_atr must be >= 0")
    gap_freeze_bars = _int(rf_raw, raw, "gap_freeze_bars", 3)
    if gap_freeze_bars < 0:
        raise ValueError("strategy: gap_freeze_bars must be >= 0")
    macro_bias_threshold = _float(rf_raw, raw, "macro_bias_threshold", 0.45)
    if not 0.0 <= macro_bias_threshold <= 1.0:
        raise ValueError("strategy: macro_bias_threshold must be in [0, 1]")
    macro_bias_mode = str(
        rf_raw.get("macro_bias_mode", raw.get("macro_bias_mode", "none"))
    )
    if macro_bias_mode not in ("none", "filter_opposing"):
        raise ValueError(
            "strategy: macro_bias_mode must be 'none' or 'filter_opposing'"
        )
    regime_filter = RegimeFilterSpec(
        vsi_enabled=_bool(rf_raw, raw, "vsi_enabled", family == "dv-zscore-regime"),
        block_regimes=block_regimes,
        gap_breaker_atr=gap_breaker_atr,
        gap_freeze_bars=gap_freeze_bars,
        panic_decel_required=_bool(
            rf_raw, raw, "panic_decel_required", family == "dv-zscore-regime"
        ),
        macro_bias_mode=macro_bias_mode,
        macro_bias_threshold=macro_bias_threshold,
    )

    atr_period = _int(ex_raw, raw, "atr_period", 14)
    if atr_period < 2:
        raise ValueError("strategy: atr_period must be >= 2")
    stop_atr = _float(ex_raw, raw, "stop_atr", default_stop)
    if stop_atr < 0.1:
        raise ValueError("strategy: stop_atr must be >= 0.1")
    reward_ratio = _float(ex_raw, raw, "reward_ratio", default_rr)
    if reward_ratio < 0.5:
        raise ValueError("strategy: reward_ratio must be >= 0.5")
    be_trigger_r = _float(ex_raw, raw, "be_trigger_r", 0.0)
    if be_trigger_r < 0.0:
        raise ValueError("strategy: be_trigger_r must be >= 0")
    trail_atr = _float(ex_raw, raw, "trail_atr", 0.0)
    if trail_atr < 0.0:
        raise ValueError("strategy: trail_atr must be >= 0")
    max_hold_bars = _int(ex_raw, raw, "max_hold_bars", default_max_hold)
    if max_hold_bars < 0:
        raise ValueError("strategy: max_hold_bars must be >= 0")
    exit_spec = ExitSpec(
        atr_period=atr_period,
        stop_atr=stop_atr,
        reward_ratio=reward_ratio,
        be_trigger_r=be_trigger_r,
        trail_atr=trail_atr,
        exit_on_reverse=_bool(ex_raw, raw, "exit_on_reverse", True),
        max_hold_bars=max_hold_bars,
    )

    return StrategySpec(
        schema_version=schema_version,
        family=family,
        entry=entry,
        regime_filter=regime_filter,
        exit=exit_spec,
        max_trades_per_day=_max_trades_per_day(raw),
    )
