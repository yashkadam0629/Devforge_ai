"""Splits documents into heading-aware chunks with a size cap and overlap."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.rag.document_loader import Document


@dataclass
class Chunk:
    id: str
    text: str
    metadata: dict[str, str] = field(default_factory=dict)


_HEADING = re.compile(r"^(#{1,4})\s+(.*)$", re.M)


def chunk_document(doc: Document, *, max_chars: int = 1200, overlap: int = 150) -> list[Chunk]:
    # 1) split on markdown headings so each chunk stays on one topic
    sections: list[tuple[str, str]] = []
    positions = [(m.start(), m.group(2).strip()) for m in _HEADING.finditer(doc.text)]
    if not positions or positions[0][0] > 0:
        positions.insert(0, (0, doc.metadata.get("title", "")))
    for i, (start, heading) in enumerate(positions):
        end = positions[i + 1][0] if i + 1 < len(positions) else len(doc.text)
        body = doc.text[start:end].strip()
        if body:
            sections.append((heading, body))

    # 2) cap each section's size, splitting on paragraph boundaries with overlap
    chunks: list[Chunk] = []
    for heading, body in sections:
        paragraphs = [p for p in re.split(r"\n\s*\n", body) if p.strip()]
        buf = ""
        for para in paragraphs:
            if buf and len(buf) + len(para) + 2 > max_chars:
                chunks.append(_mk(doc, heading, buf, len(chunks)))
                buf = buf[-overlap:] + "\n\n" + para if overlap else para
            else:
                buf = f"{buf}\n\n{para}" if buf else para
            while len(buf) > max_chars * 1.5:  # a single huge paragraph
                chunks.append(_mk(doc, heading, buf[:max_chars], len(chunks)))
                buf = buf[max_chars - overlap:]
        if buf.strip():
            chunks.append(_mk(doc, heading, buf, len(chunks)))
    return chunks


def _mk(doc: Document, heading: str, text: str, n: int) -> Chunk:
    meta = dict(doc.metadata)
    meta["section"] = heading
    return Chunk(id=f"{doc.id}#{n}", text=text.strip(), metadata=meta)
