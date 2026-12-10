"""Persistent vector store (NumPy, cosine similarity) — no external service required.

Stored in <dir>/vectors.npy + <dir>/meta.json. Vectors are L2-normalised so a dot product is
the cosine similarity. Records are keyed by chunk id; documents can be replaced/removed by
source path. Suitable for knowledge bases up to ~100k chunks; ChromaDB/FAISS can be swapped
in behind the same methods for larger corpora.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import numpy as np


class VectorStore:
    def __init__(self, directory: Path, dim: int, embedder_name: str):
        self.dir = Path(directory)
        self.dim = dim
        self.embedder_name = embedder_name
        self._lock = threading.Lock()
        self.vectors = np.zeros((0, dim), dtype=np.float32)
        self.meta: list[dict] = []
        self.doc_hashes: dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        meta_file, vec_file = self.dir / "meta.json", self.dir / "vectors.npy"
        if not (meta_file.exists() and vec_file.exists()):
            return
        data = json.loads(meta_file.read_text(encoding="utf-8"))
        if data.get("embedder") != self.embedder_name or data.get("dim") != self.dim:
            return  # different embedding model: index must be rebuilt
        self.meta, self.doc_hashes = data["records"], data.get("doc_hashes", {})
        self.vectors = np.load(vec_file)

    def save(self) -> None:
        with self._lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            np.save(self.dir / "vectors.npy", self.vectors)
            (self.dir / "meta.json").write_text(json.dumps({"embedder": self.embedder_name, "dim": self.dim,
                                                            "records": self.meta, "doc_hashes": self.doc_hashes}),
                                                encoding="utf-8")

    def __len__(self) -> int:
        return len(self.meta)

    def remove_document(self, doc_id: str) -> int:
        with self._lock:
            keep = [i for i, m in enumerate(self.meta) if m["doc_id"] != doc_id]
            removed = len(self.meta) - len(keep)
            self.meta = [self.meta[i] for i in keep]
            self.vectors = self.vectors[keep] if keep else np.zeros((0, self.dim), dtype=np.float32)
            self.doc_hashes.pop(doc_id, None)
            return removed

    def add(self, doc_id: str, doc_hash: str, records: list[dict], vectors: np.ndarray) -> None:
        self.remove_document(doc_id)
        with self._lock:
            self.meta.extend({**r, "doc_id": doc_id} for r in records)
            self.vectors = np.vstack([self.vectors, vectors.astype(np.float32)]) if len(self.vectors) else vectors
            self.doc_hashes[doc_id] = doc_hash

    def search(self, query_vector: np.ndarray, top_k: int = 5) -> list[tuple[float, dict]]:
        if not self.meta:
            return []
        scores = self.vectors @ query_vector.astype(np.float32)
        idx = np.argsort(-scores)[:top_k]
        return [(float(scores[i]), self.meta[i]) for i in idx]
