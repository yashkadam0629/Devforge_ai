"""Knowledge base endpoints: list, add documents, re-index, search (with source metadata)."""
from __future__ import annotations

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from app.orchestration.event_manager import event_manager
from app.rag.rag_engine import get_rag_engine

router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])


class DocumentIn(BaseModel):
    filename: str = Field(pattern=r"^[A-Za-z0-9_\-]+\.(md|txt)$")
    content: str = Field(min_length=20)
    title: str | None = Field(default=None, max_length=200)
    source: str | None = Field(default=None, max_length=500)
    tags: str | None = Field(default=None, max_length=300)


@router.get("")
def list_documents():
    engine = get_rag_engine()
    return {"embedder": engine.embedder.name, "chunks": len(engine.store), "documents": engine.documents()}


@router.post("", status_code=201)
async def add_document(body: DocumentIn):
    stats = get_rag_engine().add_document(body.filename, body.content, title=body.title, source=body.source,
                                          tags=body.tags)
    await event_manager.emit("knowledge.added", f"Knowledge base updated with {body.filename}.", data=stats)
    return stats


@router.post("/reindex")
def reindex():
    return get_rag_engine().index()


@router.get("/search")
def search(q: str = Query(min_length=2, max_length=500), top_k: int = Query(5, ge=1, le=20)):
    return [{"id": h.id, "score": h.score, "title": h.metadata.get("title"), "section": h.metadata.get("section"),
             "source": h.metadata.get("source"), "similarity": h.metadata.get("similarity"), "text": h.text}
            for h in get_rag_engine().search(q, top_k=top_k)]
