"""Unit tests for Hybrid Structured Knowledge Cards, Freshness & Retraction SOP."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime

from knowledge import (
    HybridKnowledgeStore,
    KnowledgeCard,
    QdrantIndex,
    is_card_fresh,
    validate_card,
)


class InMemoryCore:
    def __init__(self) -> None:
        self.cards: dict[str, dict] = {}

    def upsert_knowledge_card(self, payload: dict) -> dict:
        row = dict(payload)
        row["status"] = "active"
        row["updated_at"] = payload.get("published_at") or "2026-12-06T12:00:00Z"
        self.cards[row["card_id"]] = row
        return {"card_id": row["card_id"], "status": "active"}

    def retract_knowledge_card(self, card_id: str, reason: str) -> dict:
        self.cards[card_id]["status"] = "retracted"
        self.cards[card_id]["retracted_reason"] = reason
        for row in self.cards.values():
            row["related_ids"] = [
                r for r in row.get("related_ids") or [] if r != card_id
            ]
        return {"card_id": card_id, "status": "retracted"}

    def knowledge_cards(
        self,
        status: str = "active",
        card_type: str = "",
        ticker: str = "",
        published_after: str = "",
        limit: int = 100,
    ) -> list[dict]:
        return [
            dict(row) for row in self.cards.values() if row.get("status") == status
        ][:limit]


class KnowledgeTests(unittest.TestCase):
    def test_evidence_contract_rejects_weak_supported_and_undated_macro(self) -> None:
        for grade in ("C", "D", "E"):
            with self.assertRaises(ValueError):
                validate_card(
                    KnowledgeCard(
                        card_id="kc_bad",
                        card_type="macro_event",
                        title="Rumor",
                        summary="Unverified social post",
                        source_grade=grade,
                        verdict="supported",
                        published_at="2026-12-06T10:00:00Z",
                    )
                )

        # macro_event without published_at fails closed
        with self.assertRaises(ValueError):
            validate_card(
                KnowledgeCard(
                    card_id="kc_nodate",
                    card_type="macro_event",
                    title="FOMC undated",
                    summary="Missing timestamp",
                    source_grade="A",
                    verdict="supported",
                    published_at="",
                )
            )

    def test_fail_closed_freshness_and_retraction_sop(self) -> None:
        core = InMemoryCore()
        store = HybridKnowledgeStore(core, qdrant=QdrantIndex(url=""))
        now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)

        fresh_card = KnowledgeCard(
            card_id="kc_btc_fomc",
            card_type="macro_event",
            title="FOMC dovish tilt supports BTCUSD",
            summary="Polymarket implies 65% rate cut.",
            source_grade="A",
            verdict="supported",
            tickers=["BTCUSD", "USTEC"],
            tags=["macro/fomc"],
            published_at="2026-12-06T10:00:00Z",
            expires_at="2026-12-07T10:00:00Z",
        )
        expired_card = KnowledgeCard(
            card_id="kc_old_cpi",
            card_type="macro_event",
            title="Old CPI release",
            summary="Expired macro reading.",
            source_grade="S",
            verdict="supported",
            tickers=["BTCUSD"],
            tags=["macro/inflation"],
            published_at="2026-11-01T12:00:00Z",
            expires_at="2026-11-05T12:00:00Z",
        )
        undated_hyp = KnowledgeCard(
            card_id="kc_hyp_1",
            card_type="strategy_hypothesis",
            title="BTCUSD M15 breakout hypothesis",
            summary="Donchian breakout works in normal VSI regime.",
            source_grade="B",
            verdict="mixed",
            tickers=["BTCUSD"],
            tags=["strategy/hypothesis"],
            related_ids=["kc_btc_fomc"],
        )
        store.ingest(fresh_card)
        store.ingest(expired_card)
        store.ingest(undated_hyp)

        # Freshness cutoff excludes expired AND excludes undated cards (fail-closed!)
        res = store.search(
            "FOMC BTCUSD",
            tickers=["BTCUSD"],
            published_after="2026-12-01T00:00:00Z",
            now_utc=now,
        )
        ids = [c["card_id"] for c in res["cards"]]
        self.assertEqual(ids, ["kc_btc_fomc"])

        # Retracting kc_btc_fomc strips dangling related_ids & ingests falsification_lesson
        lesson = KnowledgeCard(
            card_id="kc_lesson_1",
            card_type="falsification_lesson",
            title="FOMC dovish tilt falsified on BTCUSD",
            summary="Crowded longs caused squeeze despite dovish FOMC.",
            source_grade="A",
            verdict="contradicted",
            tickers=["BTCUSD"],
            tags=["strategy/failure", "crypto/derivatives"],
            published_at="2026-12-06T11:30:00Z",
        )
        ret = store.retract(
            "kc_btc_fomc", "falsified by live R-sample", lesson_card=lesson
        )
        self.assertEqual(ret["status"], "retracted")
        self.assertEqual(ret["lesson_card_id"], "kc_lesson_1")
        self.assertNotIn("kc_btc_fomc", core.cards["kc_hyp_1"]["related_ids"])
        self.assertFalse(is_card_fresh(core.cards["kc_btc_fomc"], now))

        # Subsequent search no longer returns retracted card, DOES return lesson!
        after = store.search(
            "BTCUSD falsified squeeze", tickers=["BTCUSD"], now_utc=now
        )
        after_ids = [c["card_id"] for c in after["cards"]]
        self.assertNotIn("kc_btc_fomc", after_ids)
        self.assertIn("kc_lesson_1", after_ids)


if __name__ == "__main__":
    unittest.main()
