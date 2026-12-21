"""StrategySpec v2, family implementations, and 5-fixture validator."""

from strategies.families import (
    ALL_FAMILIES,
    DVZScoreRegime,
    HTFTrendPullback,
    TechnicalBasic,
)
from strategies.spec import (
    ExitSpec,
    RegimeFilterSpec,
    StrategySpec,
    parse_strategy_spec,
)
from strategies.validator import ValidationReport, synthetic_fixtures, validate_strategy

__all__ = [
    "ALL_FAMILIES",
    "DVZScoreRegime",
    "ExitSpec",
    "HTFTrendPullback",
    "RegimeFilterSpec",
    "StrategySpec",
    "TechnicalBasic",
    "ValidationReport",
    "parse_strategy_spec",
    "synthetic_fixtures",
    "validate_strategy",
]
