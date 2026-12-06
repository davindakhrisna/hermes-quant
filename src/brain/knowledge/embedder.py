"""Deterministic 384-dim dense embedder (FastEmbed ONNX with ngram fallback)."""

from __future__ import annotations

import hashlib
import importlib
import math
import re

DIM = 384
_MODEL_NAME = "BAAI/bge-small-en-v1.5"
_TOKEN_RE = re.compile(r"[a-z0-9_./+-]+")

_fastembed_model = None
_fastembed_checked = False


def _load_fastembed():
    global _fastembed_model, _fastembed_checked
    if _fastembed_checked:
        return _fastembed_model
    _fastembed_checked = True
    try:
        mod = importlib.import_module("fastembed")
        _fastembed_model = mod.TextEmbedding(model_name=_MODEL_NAME)
    except (ImportError, OSError, RuntimeError, ValueError):
        _fastembed_model = None
    return _fastembed_model


def embedder_backend() -> str:
    return "fastembed" if _load_fastembed() is not None else "ngram-384"


def _ngram_embed(text: str) -> list[float]:
    """Deterministic 384-dim signed word + character 3..5-gram projection."""
    vec = [0.0] * DIM
    tokens = _TOKEN_RE.findall(text.lower())
    features: list[tuple[str, float]] = []
    for tok in tokens:
        features.append((f"w:{tok}", 2.0))
        padded = f"<{tok}>"
        for n in (3, 4, 5):
            if len(padded) >= n:
                for i in range(len(padded) - n + 1):
                    features.append((f"c{n}:{padded[i : i + n]}", 0.5))
    for feat, weight in features:
        digest = hashlib.blake2b(feat.encode(), digest_size=8).digest()
        bucket = int.from_bytes(digest[:4], "big") % DIM
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[bucket] += sign * weight
    norm = math.sqrt(sum(x * x for x in vec))
    return [x / norm for x in vec] if norm > 0 else vec


def embed_text(text: str) -> list[float]:
    model = _load_fastembed()
    if model is not None:
        first = next(iter(model.embed([text])))
        return [float(x) for x in first]
    return _ngram_embed(text)


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / (na * nb)
