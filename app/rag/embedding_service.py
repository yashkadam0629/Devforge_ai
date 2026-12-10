"""Embedding backends.

- sentence-transformers (all-MiniLM-L6-v2) when the package is installed — dense semantic vectors
- local hashing embeddings (default fallback, no downloads, deterministic): words, word bigrams and
  character trigrams are hashed into a fixed-size vector with sublinear TF and L2 normalisation.
  This captures lexical and sub-word similarity (e.g. "authenticate" ~ "authentication"), not deep
  semantics — it is labelled as such in every search result.

Select with EMBEDDING_BACKEND=auto|local|sentence-transformers (auto prefers sentence-transformers).
"""
from __future__ import annotations

import hashlib
import importlib.util
import logging
import math
import os
import re
from functools import lru_cache
from typing import Protocol

import numpy as np

logger = logging.getLogger(__name__)
_WORD = re.compile(r"[a-z0-9]+")


class Embedder(Protocol):
    name: str
    dim: int

    def embed(self, texts: list[str]) -> np.ndarray: ...


class HashingEmbedder:
    name = "local-hashing-v1"

    def __init__(self, dim: int = 1024):
        self.dim = dim

    def _features(self, text: str) -> dict[int, float]:
        words = _WORD.findall(text.lower())
        feats: dict[int, float] = {}

        def add(token: str, weight: float):
            h = int.from_bytes(hashlib.blake2b(token.encode(), digest_size=8).digest(), "little")
            idx, sign = h % self.dim, 1.0 if (h >> 63) & 1 else -1.0
            feats[idx] = feats.get(idx, 0.0) + sign * weight

        for w in words:
            add("w:" + w, 1.0)
            padded = f"#{w}#"
            for i in range(len(padded) - 2):
                add("c:" + padded[i:i + 3], 0.35)
        for a, b in zip(words, words[1:]):
            add(f"b:{a}_{b}", 0.6)
        return feats

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            for idx, value in self._features(text).items():
                out[row, idx] = math.copysign(math.log1p(abs(value)), value)
        norms = np.linalg.norm(out, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return out / norms


class SentenceTransformerEmbedder:  # pragma: no cover - optional dependency
    name = "sentence-transformers/all-MiniLM-L6-v2"

    def __init__(self):
        from sentence_transformers import SentenceTransformer

        self.model = SentenceTransformer("all-MiniLM-L6-v2")
        self.dim = self.model.get_sentence_embedding_dimension()

    def embed(self, texts: list[str]) -> np.ndarray:
        return np.asarray(self.model.encode(texts, normalize_embeddings=True), dtype=np.float32)


@lru_cache(maxsize=1)
def get_embedder() -> Embedder:
    backend = os.environ.get("EMBEDDING_BACKEND", "auto").lower()
    if backend in ("auto", "sentence-transformers") and importlib.util.find_spec("sentence_transformers"):
        try:
            return SentenceTransformerEmbedder()
        except Exception as exc:  # model download blocked, etc.
            logger.warning("sentence-transformers unavailable (%s); using local hashing embeddings", exc)
    return HashingEmbedder()
