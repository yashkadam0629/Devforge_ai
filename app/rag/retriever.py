"""Retriever interface + a BM25 lexical implementation.

Phase 2 ships BM25 (no extra dependencies, deterministic, testable). Phase 6 adds an
embedding/vector-store retriever behind the same `Retriever.search()` interface, and
the Research Agent will not need to change.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.rag.document_chunker import Chunk, chunk_document
from app.rag.document_loader import load_documents

_TOKEN = re.compile(r"[a-z0-9][a-z0-9_+.#-]*")
_STOP = set("""a an and are as at be by for from has have how in is it of on or that the this to was
were will with you your can should use using not but if then than into when which what""".split())


def tokenize(text: str) -> list[str]:
    return [t.strip(".-") for t in _TOKEN.findall(text.lower()) if t not in _STOP and len(t) > 1]


@dataclass
class RetrievedChunk:
    id: str
    text: str
    score: float
    metadata: dict[str, str]


class Retriever(Protocol):
    def search(self, query: str, *, top_k: int = 5, min_score: float = 0.0) -> list[RetrievedChunk]: ...


class BM25Retriever:
    def __init__(self, chunks: list[Chunk], *, k1: float = 1.5, b: float = 0.75):
        self.chunks = chunks
        self.k1, self.b = k1, b
        self._tfs = [Counter(tokenize(c.text + " " + c.metadata.get("title", "") + " " + c.metadata.get("tags", "")))
                     for c in chunks]
        self._lens = [sum(tf.values()) for tf in self._tfs]
        self._avg = (sum(self._lens) / len(self._lens)) if self._lens else 0.0
        df: Counter = Counter()
        for tf in self._tfs:
            df.update(tf.keys())
        n = len(chunks)
        self._idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    @classmethod
    def from_directory(cls, directory: Path) -> "BM25Retriever":
        chunks: list[Chunk] = []
        for doc in load_documents(directory):
            chunks.extend(chunk_document(doc))
        return cls(chunks)

    def __len__(self) -> int:
        return len(self.chunks)

    def search(self, query: str, *, top_k: int = 5, min_score: float = 0.0) -> list[RetrievedChunk]:
        terms = set(tokenize(query))
        if not terms or not self.chunks:
            return []
        scored = []
        for i, tf in enumerate(self._tfs):
            s = 0.0
            for t in terms:
                f = tf.get(t)
                if f:
                    s += self._idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * self._lens[i] / self._avg))
            if s > min_score:
                scored.append((s, i))
        scored.sort(reverse=True)
        return [RetrievedChunk(self.chunks[i].id, self.chunks[i].text, round(s, 4), self.chunks[i].metadata)
                for s, i in scored[:top_k]]
