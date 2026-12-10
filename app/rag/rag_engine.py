"""RAG engine: document loading → chunking → embeddings → vector store → hybrid retrieval.

Retrieval combines dense (vector) and lexical (BM25) rankings with reciprocal-rank fusion, then
drops results whose vector similarity is below a relevance floor *and* that BM25 did not rank —
so unrelated documents are not injected into agent prompts. Every result carries its source
metadata (title, source URL/path, section, chunk id) for citations.

Indexing is incremental: documents are re-embedded only when their content hash changes.
"""
from __future__ import annotations

import hashlib
import re
import threading
from pathlib import Path

from app.config.settings import get_settings
from app.rag.document_chunker import Chunk, chunk_document
from app.rag.document_loader import Document, load_documents
from app.rag.embedding_service import Embedder, get_embedder
from app.rag.retriever import BM25Retriever, RetrievedChunk
from app.rag.vector_store import VectorStore
from app.security.path_validator import resolve_in_workspace
from app.utils.exceptions import ValidationError

INDEX_DIR = ".index"
MIN_SIMILARITY = 0.12
RRF_K = 60


class RAGEngine:
    def __init__(self, kb_dir: Path | None = None, embedder: Embedder | None = None):
        self.kb_dir = Path(kb_dir or get_settings().knowledge_base_dir)
        self.embedder = embedder or get_embedder()
        self.store = VectorStore(self.kb_dir / INDEX_DIR, self.embedder.dim, self.embedder.name)
        self._chunks: list[Chunk] = []
        self._bm25: BM25Retriever | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ indexing
    def index(self) -> dict:
        docs = load_documents(self.kb_dir)
        current = {d.id for d in docs}
        added = updated = removed = 0
        for doc_id in list(self.store.doc_hashes):
            if doc_id not in current:
                self.store.remove_document(doc_id)
                removed += 1
        chunks: list[Chunk] = []
        for d in docs:
            doc_chunks = chunk_document(d)
            chunks.extend(doc_chunks)
            h = hashlib.sha256(d.text.encode()).hexdigest()
            if self.store.doc_hashes.get(d.id) == h:
                continue
            is_new = d.id not in self.store.doc_hashes
            vectors = self.embedder.embed([self._embed_text(c) for c in doc_chunks]) if doc_chunks else None
            if vectors is not None:
                self.store.add(d.id, h, [{"chunk_id": c.id, "text": c.text, "metadata": c.metadata} for c in doc_chunks],
                               vectors)
            added += is_new
            updated += not is_new
        self.store.save()
        with self._lock:
            self._chunks = chunks
            self._bm25 = BM25Retriever(chunks)
        return {"documents": len(docs), "chunks": len(chunks), "added": added, "updated": updated, "removed": removed,
                "embedder": self.embedder.name}

    @staticmethod
    def _embed_text(c: Chunk) -> str:
        return f"{c.metadata.get('title', '')}. {c.metadata.get('section', '')}. {c.text}"

    def add_document(self, filename: str, content: str, *, title: str | None = None, source: str | None = None,
                     tags: str | None = None) -> dict:
        if not re.fullmatch(r"[A-Za-z0-9_\-]+\.(md|txt)", filename):
            raise ValidationError("Filename must be a simple .md or .txt name")
        if len(content.encode()) > 2_000_000:
            raise ValidationError("Document too large (2 MB max)")
        front = [f"{k}: {v.strip()}" for k, v in (("title", title), ("source", source), ("tags", tags)) if v]
        body = ("---\n" + "\n".join(front) + "\n---\n" if front else "") + content
        target = resolve_in_workspace(self.kb_dir, f"uploads/{filename}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
        return self.index()

    def documents(self) -> list[dict]:
        return [{"id": d.id, "title": d.metadata.get("title"), "source": d.metadata.get("source"),
                 "tags": d.metadata.get("tags"), "chars": len(d.text)} for d in load_documents(self.kb_dir)]

    # ------------------------------------------------------------------ retrieval
    def _ensure(self) -> None:
        if self._bm25 is None:
            self.index()

    def search(self, query: str, *, top_k: int = 5, min_score: float = 0.0) -> list[RetrievedChunk]:
        """Hybrid retrieval (satisfies the Retriever protocol used by the Research agent)."""
        self._ensure()
        if not query.strip() or not self.store.meta:
            return []
        pool = max(top_k * 4, 20)
        dense = self.store.search(self.embedder.embed([query])[0], top_k=pool)
        lexical = self._bm25.search(query, top_k=pool) if self._bm25 else []
        fused: dict[str, dict] = {}
        for rank, (sim, meta) in enumerate(dense):
            f = fused.setdefault(meta["chunk_id"], {"meta": meta, "rrf": 0.0, "sim": sim, "bm25": 0.0})
            f["rrf"] += 1 / (RRF_K + rank + 1)
        for rank, hit in enumerate(lexical):
            f = fused.setdefault(hit.id, {"meta": {"chunk_id": hit.id, "text": hit.text, "metadata": hit.metadata},
                                          "rrf": 0.0, "sim": 0.0, "bm25": 0.0})
            f["rrf"] += 1 / (RRF_K + rank + 1)
            f["bm25"] = hit.score
        results = []
        for f in fused.values():
            if f["sim"] < MIN_SIMILARITY and f["bm25"] <= 0.5:
                continue  # neither semantically nor lexically relevant
            score = round(f["rrf"] * 1000, 3)
            if score <= min_score:
                continue
            meta = dict(f["meta"]["metadata"])
            meta.update({"similarity": f"{f['sim']:.3f}", "bm25": f"{f['bm25']:.3f}", "embedder": self.embedder.name})
            results.append(RetrievedChunk(f["meta"]["chunk_id"], f["meta"]["text"], score, meta))
        results.sort(key=lambda r: r.score, reverse=True)
        return results[:top_k]

    def build_context(self, query: str, *, top_k: int = 5, max_chars: int = 6000) -> tuple[str, list[dict]]:
        """Context block for prompt injection + the source list for citations."""
        hits = self.search(query, top_k=top_k)
        parts, sources, size = [], [], 0
        for i, h in enumerate(hits, 1):
            block = f"[S{i}] {h.metadata.get('title')} — {h.metadata.get('section')} ({h.metadata.get('source')})\n{h.text}"
            if size + len(block) > max_chars:
                break
            parts.append(block)
            size += len(block)
            sources.append({"id": f"S{i}", "chunk": h.id, "title": h.metadata.get("title"),
                            "source": h.metadata.get("source"), "score": h.score})
        return "\n\n".join(parts), sources


_engine: RAGEngine | None = None


def get_rag_engine() -> RAGEngine:
    global _engine
    if _engine is None:
        _engine = RAGEngine()
    return _engine


def reset_rag_engine() -> None:
    global _engine
    _engine = None
