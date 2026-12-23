"""Vector search over document passages, in Qdrant.

Entity vectors stay in kg_embeddings.npz, which the cross-KG linker reads whole. Passages can run
into the millions, so they live in a real vector database. Everything here can be rebuilt from the
KG index with scripts/embed_passages.py.
"""

from __future__ import annotations

import logging
import os
import uuid
from typing import Any, Iterable

from qdrant_client import QdrantClient, models

from app.config import Settings

log = logging.getLogger(__name__)
COLLECTION = "kg_passages"


def _point_id(iri: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, iri))


class PassageIndex:
    def __init__(self, client: QdrantClient, model: str) -> None:
        self._client = client
        # Vectors from different models cannot be compared, so each model gets its own collection.
        self.collection = f"{COLLECTION}_{''.join(c if c.isalnum() else '_' for c in model)}"

    def search(self, vector: list[float], top_k: int, min_cosine: float) -> list[tuple[str, float]]:
        try:
            result = self._client.query_points(
                self.collection, query=vector, limit=top_k, score_threshold=min_cosine, with_payload=["iri"]
            )
        except Exception as exc:  # keyword and entity search must keep working without Qdrant
            log.warning("Passage vector search is unavailable: %s", exc)
            return []
        return [(p.payload["iri"], float(p.score)) for p in result.points if p.payload]

    def prepare(self, dim: int) -> None:
        if not self._client.collection_exists(self.collection):
            self._client.create_collection(
                self.collection,
                vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE, on_disk=True),
                quantization_config=models.ScalarQuantization(
                    scalar=models.ScalarQuantizationConfig(type=models.ScalarType.INT8, always_ram=True)
                ),
            )

    def hashes(self) -> dict[str, str]:
        """{iri: text hash} of every stored passage, to embed only what changed."""
        if not self._client.collection_exists(self.collection):
            return {}
        out: dict[str, str] = {}
        offset: Any = None
        while True:
            points, offset = self._client.scroll(self.collection, limit=1000, offset=offset, with_payload=["iri", "sha"])
            out.update((p.payload["iri"], p.payload["sha"]) for p in points if p.payload)
            if offset is None:
                return out

    def upsert(self, rows: Iterable[tuple[str, str, str, list[float]]]) -> None:
        self._client.upsert(self.collection, wait=True, points=[
            models.PointStruct(id=_point_id(iri), vector=vector, payload={"iri": iri, "sha": sha, "source_file": source})
            for iri, sha, source, vector in rows
        ])

    def delete(self, iris: list[str]) -> None:
        for i in range(0, len(iris), 1000):
            ids = [_point_id(iri) for iri in iris[i : i + 1000]]
            self._client.delete(self.collection, points_selector=models.PointIdsList(points=ids), wait=True)


def open_passage_index(cfg: Settings) -> PassageIndex | None:
    if cfg.qdrant_url:
        client = QdrantClient(url=cfg.qdrant_url, api_key=os.getenv("QDRANT_API_KEY") or None, timeout=10,
                              check_compatibility=False)
    elif cfg.qdrant_path:
        client = QdrantClient(path=str(cfg.qdrant_path))
    else:
        return None
    return PassageIndex(client, cfg.ollama_embed_model)
