"""Loads documents from the approved local knowledge base (knowledge_base/).

Supported: .md, .txt. Optional front matter at the top of a file:

    ---
    title: FastAPI essentials
    source: https://fastapi.tiangolo.com/
    tags: fastapi, python, api
    ---
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

SUPPORTED = {".md", ".txt"}


@dataclass
class Document:
    id: str
    text: str
    metadata: dict[str, str] = field(default_factory=dict)


def _front_matter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---", 4)
    if end == -1:
        return {}, text
    meta = {}
    for line in text[4:end].splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip()
    return meta, text[end + 4:].lstrip("\n")


def load_documents(directory: Path) -> list[Document]:
    directory = Path(directory)
    docs: list[Document] = []
    if not directory.exists():
        return docs
    for path in sorted(directory.rglob("*")):
        if path.suffix.lower() not in SUPPORTED or not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(directory).as_posix()
        if rel.startswith("."):
            continue
        meta, body = _front_matter(path.read_text(encoding="utf-8", errors="replace"))
        meta.setdefault("title", path.stem.replace("_", " ").replace("-", " ").title())
        meta.setdefault("source", f"knowledge_base/{rel}")
        meta["path"] = rel
        docs.append(Document(id=rel, text=body, metadata=meta))
    return docs
