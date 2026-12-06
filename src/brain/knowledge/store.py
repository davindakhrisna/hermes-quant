"""Hybrid Structured Knowledge Store (Postgres SSOT + Qdrant Dense Vectors).

Enforces:
- Evidence Contract validation before ingestion
- Fail-closed freshness filtering (missing published_at never matches cutoff;
  expired macro cards never leak into current context)
- Retraction SOP (atomic status='retracted', dangling edge cleanup, optional
  linked falsification_lesson meta-card)
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from datetime import UTC, datetime

from knowledge.cards import (
    KnowledgeCard,
    card_summary,
    card_to_embedding_text,
    parse_iso_utc,
    validate_card,
)
from knowledge.embedder import DIM, cosine_similarity, embed_text, embedder_backend

COLLECTION_V2 = "trading_knowledge_v2"
MAX_FULL_CARDS = 20
_WORD_RE = re.compile(r"[a-z0-9_./+-]+")


def _point_id(card_id: str) -> int:
    return int.from_bytes(hashlib.sha256(card_id.encode()).digest()[:8], "big") & (
        (1 << 63) - 1
    )


class QdrantIndex:
    """Minimal stdlib HTTP client for Qdrant structured knowledge vectors."""

    def __init__(self, url: str = "", collection: str = COLLECTION_V2) -> None:
        self.url = (url or os.environ.get("QDRANT_URL", "")).rstrip("/")
        self.collection = collection

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    def _call(
        self, method: str, path: str, body: dict | None = None, timeout: float = 5.0
    ):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
        return json.loads(raw) if raw else {}

    def ensure_collection(self) -> None:
        if not self.enabled:
            return
        try:
            self._call("GET", f"/collections/{self.collection}")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            self._call(
                "PUT",
                f"/collections/{self.collection}",
                {"vectors": {"size": DIM, "distance": "Cosine"}},
            )

    def upsert(self, card: KnowledgeCard, vector: list[float]) -> None:
        if not self.enabled:
            return
        self.ensure_collection()
        pub_dt = parse_iso_utc(card.published_at)
        exp_dt = parse_iso_utc(card.expires_at)
        payload = {
            "card_id": card.card_id,
            "card_type": card.card_type,
            "tickers": card.tickers,
            "tags": card.tags,
            "source_grade": card.source_grade,
            "verdict": card.verdict,
            "status": card.status,
            "published_at_ts": int(pub_dt.timestamp()) if pub_dt else 0,
            "expires_at_ts": int(exp_dt.timestamp()) if exp_dt else 0,
        }
        self._call(
            "PUT",
            f"/collections/{self.collection}/points?wait=true",
            {
                "points": [
                    {
                        "id": _point_id(card.card_id),
                        "vector": vector,
                        "payload": payload,
                    }
                ]
            },
        )

    def mark_retracted(self, card_id: str) -> None:
        if not self.enabled:
            return
        self._call(
            "POST",
            f"/collections/{self.collection}/points/delete?wait=true",
            {"points": [_point_id(card_id)]},
        )

    def search_ids(
        self,
        vector: list[float],
        tickers: list[str] | None = None,
        card_types: list[str] | None = None,
        published_after_ts: int | None = None,
        limit: int = 20,
    ) -> dict[str, float]:
        if not self.enabled:
            return {}
        self.ensure_collection()
        must: list[dict] = [{"key": "status", "match": {"value": "active"}}]
        if tickers:
            must.append({"key": "tickers", "match": {"any": tickers}})
        if card_types:
            must.append({"key": "card_type", "match": {"any": card_types}})
        if published_after_ts is not None:
            must.append(
                {"key": "published_at_ts", "range": {"gte": published_after_ts}}
            )
        body = {
            "vector": vector,
            "limit": limit,
            "with_payload": True,
            "filter": {"must": must},
        }
        resp = self._call("POST", f"/collections/{self.collection}/points/search", body)
        scores: dict[str, float] = {}
        for hit in resp.get("result") or []:
            cid = (hit.get("payload") or {}).get("card_id")
            if cid:
                scores[str(cid)] = float(hit.get("score") or 0.0)
        return scores


def _lexical_score(query_tokens: set[str], card: dict) -> float:
    if not query_tokens:
        return 0.0
    tags_tok = set(_WORD_RE.findall(" ".join(card.get("tags") or []).lower()))
    title_tok = set(_WORD_RE.findall(str(card.get("title") or "").lower()))
    claims_tok = set(
        _WORD_RE.findall(
            " ".join(str(c) for c in (card.get("core_claims") or [])).lower()
        )
    )
    summary_tok = set(_WORD_RE.findall(str(card.get("summary") or "").lower()))
    score = (
        4.0 * len(query_tokens & tags_tok)
        + 3.0 * len(query_tokens & title_tok)
        + 2.0 * len(query_tokens & claims_tok)
        + 1.0 * len(query_tokens & summary_tok)
    )
    return min(1.0, score / (4.0 * len(query_tokens)))


def is_card_fresh(
    card: dict,
    now_utc: datetime,
    published_after: datetime | None = None,
) -> bool:
    """Fail-closed freshness check.

    - Retracted cards never pass.
    - When published_after is set, a missing published_at NEVER matches.
    - When expires_at is set and <= now_utc, the card is stale and excluded.
    """
    if card.get("status", "active") != "active":
        return False
    exp_dt = parse_iso_utc(str(card.get("expires_at") or ""))
    if exp_dt is not None and now_utc >= exp_dt:
        return False
    if published_after is not None:
        pub_dt = parse_iso_utc(str(card.get("published_at") or ""))
        if pub_dt is None or pub_dt < published_after:
            return False
    return True


class HybridKnowledgeStore:
    """Coordinates Postgres SSOT (via core_client) and Qdrant vector retrieval."""

    def __init__(self, core, qdrant: QdrantIndex | None = None) -> None:
        self.core = core
        self.qdrant = qdrant if qdrant is not None else QdrantIndex()

    def ingest(self, card: KnowledgeCard) -> dict:
        validate_card(card)
        res = self.core.upsert_knowledge_card(card.to_payload())
        qdrant_error = ""
        if self.qdrant.enabled:
            try:
                vec = embed_text(card_to_embedding_text(card))
                self.qdrant.upsert(card, vec)
            except (OSError, ValueError, RuntimeError, urllib.error.URLError) as exc:
                qdrant_error = str(exc)
        return {
            "card_id": card.card_id,
            "status": res.get("status", "active"),
            "embedder": embedder_backend(),
            "qdrant_error": qdrant_error,
        }

    def retract(
        self,
        card_id: str,
        reason: str,
        lesson_card: KnowledgeCard | None = None,
    ) -> dict:
        if not reason.strip():
            raise ValueError("knowledge: retraction reason is required")
        if lesson_card is not None:
            if lesson_card.card_type != "falsification_lesson":
                raise ValueError(
                    "knowledge: lesson_card must have card_type='falsification_lesson'"
                )
            validate_card(lesson_card)
        self.core.retract_knowledge_card(card_id, reason)
        qdrant_error = ""
        if self.qdrant.enabled:
            try:
                self.qdrant.mark_retracted(card_id)
            except (OSError, ValueError, RuntimeError, urllib.error.URLError) as exc:
                qdrant_error = str(exc)
        lesson_id = ""
        if lesson_card is not None:
            self.ingest(lesson_card)
            lesson_id = lesson_card.card_id
        return {
            "card_id": card_id,
            "status": "retracted",
            "lesson_card_id": lesson_id,
            "qdrant_error": qdrant_error,
        }

    def search(
        self,
        query: str,
        tickers: list[str] | None = None,
        card_types: list[str] | None = None,
        published_after: str | None = None,
        now_utc: datetime | None = None,
        limit: int = 8,
        detail: str = "summary",
    ) -> dict:
        now = (now_utc or datetime.now(UTC)).astimezone(UTC)
        pub_cutoff = parse_iso_utc(published_after) if published_after else None
        if published_after and pub_cutoff is None:
            raise ValueError(f"knowledge: invalid published_after {published_after!r}")

        norm_tickers = [t.upper() for t in (tickers or []) if t]
        query_vec = embed_text(query) if query.strip() else []
        query_tokens = set(_WORD_RE.findall(query.lower()))

        qdrant_scores: dict[str, float] = {}
        qdrant_error = ""
        if self.qdrant.enabled and query_vec:
            try:
                qdrant_scores = self.qdrant.search_ids(
                    query_vec,
                    tickers=norm_tickers or None,
                    card_types=card_types or None,
                    published_after_ts=int(pub_cutoff.timestamp())
                    if pub_cutoff
                    else None,
                    limit=max(20, limit * 3),
                )
            except (OSError, ValueError, RuntimeError, urllib.error.URLError) as exc:
                qdrant_error = str(exc)

        # Fetch active cards from Postgres SSOT for authoritative metadata & fail-closed filter.
        # Pass single card_type / ticker & RFC3339 published_after down to SQL so
        # older high-value cards are never pushed out by high-frequency daily cards.
        pub_rfc3339 = (
            pub_cutoff.isoformat().replace("+00:00", "Z") if pub_cutoff else ""
        )
        single_type = card_types[0] if card_types and len(card_types) == 1 else ""
        single_ticker = norm_tickers[0] if len(norm_tickers) == 1 else ""
        ssot_cards = self.core.knowledge_cards(
            status="active",
            card_type=single_type,
            ticker=single_ticker,
            published_after=pub_rfc3339,
            limit=200,
        )
        # Hydrate any Qdrant-matched cards that fell outside the top-200 SQL slice.
        by_id = {str(c.get("card_id") or ""): c for c in ssot_cards}
        for qid in qdrant_scores:
            if qid and qid not in by_id and hasattr(self.core, "knowledge_card"):
                try:
                    fetched = self.core.knowledge_card(qid)
                    if fetched and fetched.get("status") == "active":
                        ssot_cards.append(fetched)
                        by_id[qid] = fetched
                except (OSError, ValueError, KeyError, RuntimeError):
                    continue

        ranked: list[tuple[float, dict]] = []
        for card in ssot_cards:
            if not is_card_fresh(card, now, pub_cutoff):
                continue
            if card_types and card.get("card_type") not in card_types:
                continue
            if norm_tickers:
                card_tickers = {str(t).upper() for t in (card.get("tickers") or [])}
                if not (card_tickers & set(norm_tickers)):
                    continue

            cid = str(card.get("card_id") or "")
            if cid in qdrant_scores:
                vec_score = qdrant_scores[cid]
            elif query_vec:
                vec_score = cosine_similarity(
                    query_vec, embed_text(card_to_embedding_text(card))
                )
            else:
                vec_score = 0.0
            lex_score = _lexical_score(query_tokens, card)

            pub_dt = parse_iso_utc(
                str(card.get("published_at") or card.get("updated_at") or "")
            )
            age_days = (
                max(0.0, (now - pub_dt).total_seconds() / 86400.0) if pub_dt else 30.0
            )
            recency = 1.0 / (1.0 + age_days / 7.0)

            hybrid = 0.60 * vec_score + 0.25 * lex_score + 0.15 * recency
            ranked.append((hybrid, card))

        ranked.sort(key=lambda item: item[0], reverse=True)
        cap = min(limit, MAX_FULL_CARDS) if detail == "full" else limit
        results = []
        for score, card in ranked[:cap]:
            row = dict(card) if detail == "full" else card_summary(card)
            row["score"] = round(score, 4)
            results.append(row)

        return {
            "cards": results,
            "total_matched": len(ranked),
            "embedder": embedder_backend(),
            "qdrant_error": qdrant_error,
        }
