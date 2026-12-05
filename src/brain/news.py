"""Deterministic news blackout windows (lane A).

The LLM never decides whether trading halts. The calendar does.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

TIER1_LEAD = timedelta(minutes=120)
TIER2_LEAD = timedelta(minutes=30)
COOLDOWN = timedelta(minutes=30)
VOLATILITY_LIMIT = 1.5


@dataclass(frozen=True)
class Event:
    name: str
    at: datetime
    tier: int


def _active(event: Event, now: datetime) -> bool:
    lead = TIER1_LEAD if event.tier == 1 else TIER2_LEAD if event.tier == 2 else None
    if lead is None:
        return False
    return event.at - lead <= now <= event.at + COOLDOWN


def halt_state(now: datetime, events: list[Event], atr_ratio: float = 0.0) -> tuple[bool, str]:
    for event in events:
        if _active(event, now):
            return True, f"{event.name} blackout (tier {event.tier})"
    if atr_ratio >= VOLATILITY_LIMIT:
        for event in events:
            if event.tier == 1 and event.at + COOLDOWN < now <= event.at + COOLDOWN + timedelta(hours=1):
                return True, f"{event.name} cooldown (atr ratio {atr_ratio:.2f})"
    return False, ""
