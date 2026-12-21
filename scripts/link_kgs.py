#!/usr/bin/env python3
"""Build materialized Cross-KG links (CSLS + balanced-dustbin Sinkhorn OT + lexical + structural)."""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

load_dotenv(PROJECT_ROOT / ".env")

from app.kg_linker import build_cross_kg_links  # noqa: E402

SAMPLE_PROBES = [
    ("DisabilityTypeAll", "https://bdai.bike-csecu.com/knowledgegraph/dimensions/disabilitytype/tbox#DisabilityTypeAll"),
    ("SchoolAgeGroup", "https://bdai.bike-csecu.com/knowledgegraph/dimensions/agegroup/tbox#SchoolAgeGroup"),
    ("HouseByAdm5ResElectricity", "https://bdai.bike-csecu.com/knowledgegraph/datasets/socioeconomic/tbox#HouseByAdm5ResElectricity"),
    ("ADM1", "https://bdai.bike-csecu.com/knowledgegraph/dimensions/geography/tbox#ADM1"),
    ("CHITTAGONG (ADM2#2015)", "https://bdai.bike-csecu.com/knowledgegraph/dimensions/geography/abox/ADM2#2015"),
]


def main() -> int:
    parser = argparse.ArgumentParser(description="Build cross-KG entity alignment links.")
    parser.add_argument("--db", default=os.getenv("DB_PATH", "data/entity_torch.db"))
    parser.add_argument("--embeddings", default=os.getenv("EMBEDDINGS_PATH", "data/kg_embeddings.npz"))
    parser.add_argument("--max-per-entity", type=int, default=12)
    parser.add_argument("--max-per-target-kg", type=int, default=5)
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path
    emb_path = Path(args.embeddings)
    if not emb_path.is_absolute():
        emb_path = PROJECT_ROOT / emb_path

    print(f"Building cross-KG links: db={db_path} embeddings={emb_path}", flush=True)
    summary = build_cross_kg_links(
        db_path=db_path,
        embeddings_path=emb_path,
        max_per_entity=args.max_per_entity,
        max_per_target_kg=args.max_per_target_kg,
    )
    print(f"\n=== SUMMARY ===")
    for k, v in summary.items():
        print(f"  {k}: {v}")

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        print("\n=== KG PARTITIONS ===")
        for r in conn.execute("SELECT * FROM kg_partitions ORDER BY entity_count DESC").fetchall():
            print(
                f"  {r['kg_id']:32s} | {r['label']:24s} | ent={r['entity_count']:6d} | "
                f"emb={r['embedded_count']:3d} | out={r['outbound_links']:4d} | in={r['inbound_links']:4d}"
            )

        print("\n=== SAMPLE CROSS-KG LINKS ===")
        for name, iri in SAMPLE_PROBES:
            rows = conn.execute(
                """
                SELECT l.target_kg, l.relation, l.score, l.cosine, l.csls, l.sinkhorn,
                       l.lexical, l.structural, l.method, l.evidence, e.label, e.local_name
                FROM cross_kg_links l
                JOIN entities e ON e.iri = l.target_iri
                WHERE l.source_iri = ?
                ORDER BY l.score DESC
                LIMIT 8
                """,
                (iri,),
            ).fetchall()
            print(f"\n  [{name}] ({len(rows)} shown):")
            if not rows:
                print("    (no materialized links)")
            for r in rows:
                print(
                    f"    score={r['score']:.3f} [{r['relation']:12s}] [{r['target_kg']}] "
                    f"{r['label']} ({r['local_name']}) | {r['method']} | {r['evidence']}"
                )
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
