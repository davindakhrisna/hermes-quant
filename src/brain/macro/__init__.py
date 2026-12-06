"""Macro & positioning intelligence subpackage (USD pairs: BTCUSD, USTEC, XAUUSD)."""

from macro.bias import SUPPORTED_INSTRUMENTS, align_macro_to_bars, build_macro_bias
from macro.derivatives import evaluate_positioning, fetch_btc_derivatives
from macro.polymarket import classify_fomc_bucket, fetch_fomc_odds, parse_fomc_events

__all__ = [
    "SUPPORTED_INSTRUMENTS",
    "align_macro_to_bars",
    "build_macro_bias",
    "classify_fomc_bucket",
    "evaluate_positioning",
    "fetch_btc_derivatives",
    "fetch_fomc_odds",
    "parse_fomc_events",
]
