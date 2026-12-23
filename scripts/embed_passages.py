#!/usr/bin/env python3
"""Embed document passages into Qdrant. Only new and changed passages are sent, so it can be rerun."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path
from typing import Callable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import settings  # noqa: E402
from app.passage_index import PassageIndex, open_passage_index  # noqa: E402
from ingest.graph import digest  # noqa: E402
from scripts.embed_kg import embed_batch  # noqa: E402
from scripts.index_kg import PASSAGE_TEXT  # noqa: E402


def sync(db_path: Path, index: PassageIndex, embed: Callable[[list[str]], list[list[float]]], batch_size: int = 16) -> dict[str, int]:
    """Make the vector index match the passages in the KG index."""
    stored = index.hashes()
    current: set[str] = set()
    batch: list[tuple[str, str, str, str]] = []
    embedded = 0

    def flush() -> None:
        nonlocal embedded
        if not batch:
            return
        vectors = embed([text for *_, text in batch])
        if len(vectors) != len(batch):
            raise RuntimeError(f"Got {len(vectors)} vectors for {len(batch)} passages")
        index.prepare(len(vectors[0]))
        index.upsert((iri, sha, source, v) for (iri, sha, source, _), v in zip(batch, vectors))
        embedded += len(batch)
        batch.clear()
        print(f"  embedded {embedded:,}", flush=True)

    conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT t.subject, e.label, t.object, t.source_file FROM triples t JOIN entities e ON e.iri = t.subject "
            "WHERE t.predicate = ?", (PASSAGE_TEXT,),
        )
        for iri, label, text, source in rows:
            current.add(iri)
            full = f"{label}\n{text}"
            sha = digest(full, size=32)
            if stored.get(iri) != sha:
                batch.append((iri, sha, source, full))
                if len(batch) >= batch_size:
                    flush()
        flush()
    finally:
        conn.close()
    stale = [iri for iri in stored if iri not in current]
    index.delete(stale)
    return {"passages": len(current), "embedded": embedded, "removed": len(stale)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=settings.db_path)
    parser.add_argument("--base-url", default=settings.ollama_base_url)
    parser.add_argument("--batch-size", type=int, default=16)
    args = parser.parse_args()
    index = open_passage_index(settings)
    if index is None:
        print("Set QDRANT_URL (or QDRANT_PATH for testing) in .env first.", file=sys.stderr)
        return 1
    result = sync(args.db, index, lambda texts: embed_batch(args.base_url, settings.ollama_embed_model, texts, "2m"), args.batch_size)
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
