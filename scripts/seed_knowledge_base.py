"""Build (or refresh) the knowledge-base index, optionally importing extra .md/.txt files first.

Usage:
  python scripts/seed_knowledge_base.py                       # index knowledge_base/
  python scripts/seed_knowledge_base.py ~/docs/fastapi/*.md   # copy files into knowledge_base/imported/, then index
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(paths: list[str]) -> None:
    from app.config.settings import get_settings
    from app.rag.rag_engine import RAGEngine

    kb = get_settings().knowledge_base_dir
    dest = kb / "imported"
    for raw in paths:
        p = Path(raw).expanduser()
        if p.suffix.lower() in (".md", ".txt") and p.is_file():
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copy(p, dest / p.name)
            print(f"Imported {p.name}")
        else:
            print(f"Skipped {raw} (only .md/.txt files)")
    stats = RAGEngine(kb).index()
    print(f"Indexed {stats['documents']} documents / {stats['chunks']} chunks with {stats['embedder']} "
          f"(added {stats['added']}, updated {stats['updated']}, removed {stats['removed']}).")


if __name__ == "__main__":
    main(sys.argv[1:])
