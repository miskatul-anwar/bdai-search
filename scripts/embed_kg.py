#!/usr/bin/env python3
"""Precompute L2-normalized qwen3-embedding:4b vectors for BIKE-CSECU KG entities."""

from __future__ import annotations

import argparse
import os
import sqlite3
import time
from pathlib import Path

import httpx
import numpy as np
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"


def split_iri(iri: str) -> str:
    if "#" in iri:
        return iri.rsplit("#", 1)[1]
    if "/" in iri:
        return iri.rsplit("/", 1)[1]
    return iri


def load_entities(db_path: Path, include_adm4: bool) -> list[tuple[str, str]]:
    conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        excluded = (
            ("dimensions/geography/abox/ADM5.ttl",)
            if include_adm4
            else ("dimensions/geography/abox/ADM4.ttl", "dimensions/geography/abox/ADM5.ttl")
        )
        placeholders = ",".join("?" for _ in excluded)
        rows = conn.execute(
            f"""
            SELECT iri, local_name, label, kind, source_file
            FROM entities
            WHERE kind != 'Observation'
              AND iri LIKE 'http%'
              AND source_file NOT IN ({placeholders})
              AND source_file NOT GLOB 'datasets/*/abox/passages/*'  -- see scripts/embed_passages.py
            ORDER BY CASE kind
                WHEN 'Dataset' THEN 0
                WHEN 'Class' THEN 1
                WHEN 'Property' THEN 2
                WHEN 'LevelMember' THEN 3
                ELSE 4
            END, local_name
            """,
            excluded,
        ).fetchall()

        iris = [r["iri"] for r in rows]
        snippet_map: dict[str, list[str]] = {iri: [] for iri in iris}

        # Batch fetch snippets
        for i in range(0, len(iris), 400):
            chunk = iris[i : i + 400]
            ph = ",".join("?" for _ in chunk)
            t_rows = conn.execute(
                f"""
                SELECT subject, predicate, object, is_literal
                FROM triples
                WHERE subject IN ({ph})
                """,
                chunk,
            ).fetchall()
            for tr in t_rows:
                s = tr["subject"]
                if len(snippet_map[s]) >= 6:
                    continue
                pred = split_iri(tr["predicate"])
                obj = tr["object"]
                if tr["is_literal"]:
                    snippet_map[s].append(f"{pred}: {obj[:90]}")
                elif tr["predicate"] != RDF_TYPE:
                    snippet_map[s].append(f"{pred}: {split_iri(obj)}")

        out: list[tuple[str, str]] = []
        for r in rows:
            iri = r["iri"]
            snips = "; ".join(snippet_map.get(iri, []))
            text = f"{r['label']} ({r['kind']}) — {r['local_name']}"
            if snips:
                text += f". {snips}"
            out.append((iri, text))
        return out
    finally:
        conn.close()


def embed_batch(
    base_url: str,
    model: str,
    texts: list[str],
    keep_alive: str | int,
    retries: int = 3,
) -> list[list[float]]:
    payload = {"model": model, "input": texts, "keep_alive": keep_alive}
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            with httpx.Client(timeout=180.0) as client:
                resp = client.post(f"{base_url}/api/embed", json=payload)
                resp.raise_for_status()
                return resp.json()["embeddings"]
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(1.5 * attempt)
    assert last_exc is not None
    raise last_exc


def main() -> int:
    parser = argparse.ArgumentParser(description="Embed high-signal KG entities via tunneled Ollama.")
    parser.add_argument("--db", default=os.getenv("DB_PATH", "data/entity_torch.db"))
    parser.add_argument("--out", default=os.getenv("EMBEDDINGS_PATH", "data/kg_embeddings.npz"))
    parser.add_argument("--model", default=os.getenv("OLLAMA_EMBED_MODEL", "qwen3-embedding:8b"))
    parser.add_argument(
        "--base-url",
        default=f"http://127.0.0.1:{os.getenv('LOCAL_OLLAMA_PORT', '11435')}",
    )
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--include-adm4", action="store_true")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = PROJECT_ROOT / out_path

    t0 = time.perf_counter()
    items = load_entities(db_path, include_adm4=args.include_adm4)
    print(f"Loaded {len(items):,} entities for embedding with {args.model} -> {out_path}", flush=True)

    iris: list[str] = []
    vectors: list[list[float]] = []
    n = len(items)
    for start in range(0, n, args.batch_size):
        batch = items[start : start + args.batch_size]
        is_last = start + args.batch_size >= n
        bt0 = time.perf_counter()
        vecs = embed_batch(
            args.base_url,
            args.model,
            [t for _, t in batch],
            keep_alive=0 if is_last else "2m",
        )
        iris.extend(iri for iri, _ in batch)
        vectors.extend(vecs)
        dt = time.perf_counter() - bt0
        print(f"  [{min(start + args.batch_size, n):>4}/{n}] embedded batch in {dt:.2f}s", flush=True)

    arr = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    arr = (arr / norms).astype(np.float16)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_path.with_name(out_path.name + ".tmp.npz")
    np.savez_compressed(
        tmp_out,
        iris=np.asarray(iris, dtype=object),
        vectors=arr,
        model=np.asarray([args.model]),
        dim=np.asarray([arr.shape[1]], dtype=np.int32),
    )
    tmp_out.replace(out_path)

    total_dt = time.perf_counter() - t0
    mb = out_path.stat().st_size / (1024 * 1024)
    print(f"Saved {len(iris):,} normalized vectors (dim={arr.shape[1]}, float16, {mb:.2f} MB) in {total_dt:.2f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
