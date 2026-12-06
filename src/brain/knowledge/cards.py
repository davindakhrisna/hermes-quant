"""Structured KnowledgeCard schema and Evidence Contract validation."""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

CARD_TYPES = (
    "macro_event",
    "market_regime",
    "trade_postmortem",
    "strategy_hypothesis",
    "falsification_lesson",
)
SOURCE_GRADES = ("S", "A", "B", "C", "D", "E")
VERDICTS = ("supported", "contradicted", "mixed", "insufficient")


@dataclass
class KnowledgeCard:
    card_id: str
    card_type: str
    title: str
    summary: str
    source_grade: str
    verdict: str
    tickers: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    source_url: str = ""
    core_claims: list[str] = field(default_factory=list)
    fact_check: dict[str, list[str]] = field(
        default_factory=lambda: {
            "verified": [],
            "discrepancies": [],
            "unverifiable": [],
        }
    )
    takeaways: list[str] = field(default_factory=list)
    boundaries: list[str] = field(default_factory=list)
    related_ids: list[str] = field(default_factory=list)
    published_at: str = ""
    expires_at: str = ""
    status: str = "active"
    retracted_reason: str = ""

    def to_payload(self) -> dict:
        return asdict(self)


def make_card_id(prefix: str, seed: str) -> str:
    digest = hashlib.sha256(seed.encode()).hexdigest()[:12]
    return f"kc_{prefix}_{digest}"


def parse_iso_utc(raw: str) -> datetime | None:
    if not raw or not str(raw).strip():
        return None
    return datetime.fromisoformat(str(raw)).astimezone(UTC)


def validate_card(card: KnowledgeCard) -> None:
    if not card.card_id.strip():
        raise ValueError("knowledge: card_id is required")
    if card.card_type not in CARD_TYPES:
        raise ValueError(f"knowledge: invalid card_type {card.card_type!r}")
    if not card.title.strip() or not card.summary.strip():
        raise ValueError("knowledge: title and summary are required")
    if card.source_grade not in SOURCE_GRADES:
        raise ValueError(f"knowledge: invalid source_grade {card.source_grade!r}")
    if card.verdict not in VERDICTS:
        raise ValueError(f"knowledge: invalid verdict {card.verdict!r}")
    if card.verdict == "supported" and card.source_grade in ("C", "D", "E"):
        raise ValueError(
            "knowledge: evidence contract forbids verdict='supported' for C/D/E source grade"
        )
    if card.card_type == "macro_event" and parse_iso_utc(card.published_at) is None:
        raise ValueError(
            "knowledge: macro_event cards require a valid published_at timestamp"
        )
    if card.published_at and parse_iso_utc(card.published_at) is None:
        raise ValueError("knowledge: invalid published_at timestamp")
    if card.expires_at and parse_iso_utc(card.expires_at) is None:
        raise ValueError("knowledge: invalid expires_at timestamp")


def card_to_embedding_text(card: KnowledgeCard | dict) -> str:
    data = card.to_payload() if isinstance(card, KnowledgeCard) else card
    parts = [
        str(data.get("card_type") or ""),
        " ".join(data.get("tickers") or []),
        " ".join(data.get("tags") or []),
        str(data.get("title") or ""),
        str(data.get("summary") or ""),
        " ".join(str(x) for x in (data.get("core_claims") or [])),
        " ".join(str(x) for x in (data.get("takeaways") or [])),
        " ".join(str(x) for x in (data.get("boundaries") or [])),
    ]
    return "\n".join(p for p in parts if p).strip()


def card_summary(card: dict) -> dict:
    return {
        "card_id": card.get("card_id", ""),
        "card_type": card.get("card_type", ""),
        "title": card.get("title", ""),
        "summary": card.get("summary", ""),
        "tickers": card.get("tickers") or [],
        "tags": card.get("tags") or [],
        "source_grade": card.get("source_grade", ""),
        "verdict": card.get("verdict", ""),
        "published_at": card.get("published_at", ""),
        "expires_at": card.get("expires_at", ""),
    }
