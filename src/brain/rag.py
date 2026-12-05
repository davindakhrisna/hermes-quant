"""Small RAG layer over Qdrant with local hashed embeddings.

No embedding API key is required: texts are tokenised, hashed into a fixed
number of buckets with signs, and L2-normalised. That is enough to retrieve
similar trade contexts and keeps the stack free of external dependencies.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import urllib.error
import urllib.request

QDRANT_URL = os.environ.get("QDRANT_URL", "http://qdrant:6333")
COLLECTION = "trading_memory"
DIM = 128
WORD = re.compile(r"[a-z0-9]+")


def _hash(text: str, salt: str) -> int:
    digest = hashlib.sha256((salt + ":" + text).encode()).digest()
    return int.from_bytes(digest[:8], "big")


def embed(text: str) -> list[float]:
    vector = [0.0] * DIM
    for word in WORD.findall(text.lower()):
        bucket = _hash(word, "bucket") % DIM
        sign = 1.0 if _hash(word, "sign") % 2 == 0 else -1.0
        vector[bucket] += sign
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        return vector
    return [value / norm for value in vector]


def _request(method: str, path: str, body: dict | None = None, timeout: float = 5.0):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(QDRANT_URL + path, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = response.read()
    return json.loads(payload) if payload else {}


def ensure_collection() -> None:
    try:
        _request("PUT", f"/collections/{COLLECTION}", {
            "vectors": {"size": DIM, "distance": "Cosine"},
        })
    except urllib.error.HTTPError as exc:
        if exc.code != 409:
            raise


def upsert(doc_id: str, text: str, meta: dict) -> None:
    point = _hash(doc_id, "point") % (2**63 - 1)
    _request("PUT", f"/collections/{COLLECTION}/points?wait=true", {
        "points": [{
            "id": point,
            "vector": embed(text),
            "payload": {"doc_id": doc_id, "text": text, **meta},
        }],
    })


def search(text: str, limit: int = 5) -> list[dict]:
    response = _request("POST", f"/collections/{COLLECTION}/points/search", {
        "vector": embed(text), "limit": limit, "with_payload": True,
    })
    return [row.get("payload", {}) for row in response.get("result", [])]


def available() -> bool:
    try:
        _request("GET", "/collections", timeout=2.0)
        return True
    except Exception:  # noqa: BLE001 - RAG is optional at runtime
        return False
