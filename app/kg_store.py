"""Read-only SQLite + FTS5 Knowledge Graph store with IRI matching and 3D graph payloads."""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any

import numpy as np

from app.kg_linker import kg_label_of, kg_partition_of
from app.observations import ObservationStore

RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
BNODE_GEN_RE = re.compile(r"^n[0-9a-f]{24,}b(\d+)$")
KIND_ORDER = ("Class", "Property", "Dataset", "LevelMember", "Observation", "Entity")


def format_label(iri: str, raw_label: str) -> str:
    """Format generated rdflib blank-node identifiers cleanly for UI display."""
    if "://" not in iri:
        m = BNODE_GEN_RE.match(raw_label.strip()) or BNODE_GEN_RE.match(iri.strip())
        if m:
            return f"Component #{m.group(1)}"
        if iri.startswith("_:") and len(raw_label) > 28:
            return "Blank Node"
    return raw_label


def split_iri(iri: str) -> tuple[str, str]:
    if "#" in iri:
        ns, local = iri.rsplit("#", 1)
        return ns + "#", local
    if "/" in iri:
        ns, local = iri.rsplit("/", 1)
        return ns + "/", local
    return "", iri


def humanize_local(local: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|[_#\-]+", " ", local).strip() or local


def _fts_tokens(raw: str) -> list[str]:
    """Word runs in any script: letters, digits and combining marks (Bengali vowel signs are
    marks, so splitting on them would break words), plus '_'. Everything else separates."""
    tokens: list[str] = []
    cur: list[str] = []
    for ch in raw:
        if ch == "_" or unicodedata.category(ch)[0] in "LNM":
            cur.append(ch)
        elif cur:
            tokens.append("".join(cur))
            cur = []
    if cur:
        tokens.append("".join(cur))
    return tokens


def sanitize_fts_query(raw: str) -> str:
    """Turn arbitrary text (including IRIs with :, /, #, -) into safe FTS5 token queries."""
    tokens = _fts_tokens(raw)
    if not tokens:
        return ""
    # Deduplicate while preserving order; limit to 8 tokens
    seen: set[str] = set()
    parts: list[str] = []
    for tok in tokens:
        low = tok.lower()
        if low in seen:
            continue
        seen.add(low)
        parts.append(f'"{tok}"*')
        if len(parts) >= 8:
            break
    return " AND ".join(parts)


class KGStore:
    def __init__(
        self, db_path: Path, embeddings_path: Path | None = None, observations_path: Path | None = None
    ) -> None:
        self._db_path = db_path
        self._observations = ObservationStore(observations_path)
        self._embeddings_path = embeddings_path
        self._emb_loaded = False
        self._emb_iris: list[str] = []
        self._emb_vectors: np.ndarray | None = None
        self._emb_model: str | None = None

    @property
    def available(self) -> bool:
        return self._db_path.exists()

    def _ensure_embeddings(self) -> bool:
        if self._emb_loaded:
            return self._emb_vectors is not None
        self._emb_loaded = True
        if not self._embeddings_path or not self._embeddings_path.exists():
            return False
        try:
            data = np.load(str(self._embeddings_path), allow_pickle=True)
            vecs = data["vectors"].astype(np.float32)
            # Ensure L2 normalized
            norms = np.linalg.norm(vecs, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            self._emb_vectors = vecs / norms
            self._emb_iris = [str(x) for x in data["iris"].tolist()]
            self._emb_model = str(data["model"][0]) if "model" in data else None
            return True
        except Exception:
            self._emb_vectors = None
            self._emb_iris = []
            return False

    def reload_embeddings(self) -> None:
        """Drop the cached vectors so the next search reloads the embeddings file."""
        self._emb_loaded = False
        self._emb_vectors = None
        self._emb_iris = []
        self._emb_model = None

    def vector_search(
        self,
        query_embedding: list[float],
        top_k: int = 40,
        min_cosine: float = 0.42,
    ) -> list[tuple[str, float]]:
        if not self._ensure_embeddings() or self._emb_vectors is None or not query_embedding:
            return []
        q_vec = np.asarray(query_embedding, dtype=np.float32)
        if q_vec.shape[0] != self._emb_vectors.shape[1]:
            return []
        q_norm = float(np.linalg.norm(q_vec))
        if q_norm == 0.0:
            return []
        q_vec = q_vec / q_norm
        sims = self._emb_vectors @ q_vec
        k = min(top_k, sims.shape[0])
        top_idx = np.argpartition(sims, -k)[-k:]
        top_sorted = top_idx[np.argsort(sims[top_idx])[::-1]]
        return [
            (self._emb_iris[int(i)], float(sims[int(i)]))
            for i in top_sorted
            if float(sims[int(i)]) >= min_cosine
        ]

    def _connect(self) -> sqlite3.Connection:
        uri = f"file:{self._db_path.resolve()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _has_table(conn: sqlite3.Connection, table_name: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
            (table_name,),
        ).fetchone()
        return row is not None

    def get_stats(self) -> dict[str, Any]:
        if not self.available:
            return {"indexed": False, "db_path": str(self._db_path)}
        self._ensure_embeddings()
        conn = self._connect()
        try:
            rows = conn.execute("SELECT key, value FROM stats").fetchall()
            raw = {r["key"]: r["value"] for r in rows}
            kinds: dict[str, int] = {}
            for k, v in raw.items():
                if k.startswith("kind_"):
                    kinds[k[5:]] = int(v)
            return {
                "indexed": True,
                "total_entities": int(raw.get("total_entities", 0)),
                "total_triples": int(raw.get("total_triples", 0)),
                "files_indexed": int(raw.get("files_indexed", 0)),
                "total_observations": int(raw.get("total_observations", 0)),
                "indexed_at": raw.get("indexed_at"),
                "kinds": kinds,
                "db_size_mb": round(self._db_path.stat().st_size / (1024 * 1024), 2),
                "embeddings_count": len(self._emb_iris),
                "embeddings_model": self._emb_model,
                "kg_partitions": int(raw.get("kg_partitions_count", 0)),
                "cross_kg_links": int(raw.get("cross_kg_links_count", 0)),
            }
        finally:
            conn.close()

    def list_kgs(self) -> dict[str, Any]:
        if not self.available:
            return {"partitions": [], "bridges": [], "total_partitions": 0, "total_links": 0}
        conn = self._connect()
        try:
            partitions: list[dict[str, Any]] = []
            if self._has_table(conn, "kg_partitions"):
                rows = conn.execute(
                    "SELECT * FROM kg_partitions ORDER BY entity_count DESC, kg_id ASC"
                ).fetchall()
                partitions = [
                    {
                        "kg_id": r["kg_id"],
                        "label": r["label"],
                        "entity_count": int(r["entity_count"]),
                        "embedded_count": int(r["embedded_count"]),
                        "outbound_links": int(r["outbound_links"]),
                        "inbound_links": int(r["inbound_links"]),
                    }
                    for r in rows
                ]
            bridges: list[dict[str, Any]] = []
            total_links = 0
            if self._has_table(conn, "cross_kg_links"):
                total_links = int(
                    conn.execute("SELECT COUNT(*) FROM cross_kg_links").fetchone()[0]
                )
                b_rows = conn.execute(
                    """
                    SELECT source_kg, target_kg, COUNT(*) AS cnt, AVG(score) AS avg_score
                    FROM cross_kg_links
                    GROUP BY source_kg, target_kg
                    ORDER BY cnt DESC, avg_score DESC
                    LIMIT 60
                    """
                ).fetchall()
                bridges = [
                    {
                        "source_kg": r["source_kg"],
                        "source_label": kg_label_of(r["source_kg"]),
                        "target_kg": r["target_kg"],
                        "target_label": kg_label_of(r["target_kg"]),
                        "count": int(r["cnt"]),
                        "avg_score": round(float(r["avg_score"]), 3),
                    }
                    for r in b_rows
                ]
            return {
                "partitions": partitions,
                "bridges": bridges,
                "total_partitions": len(partitions),
                "total_links": total_links,
            }
        finally:
            conn.close()

    def _get_cross_kg_links_conn(
        self,
        conn: sqlite3.Connection,
        iri: str,
        entity_kg: str,
        limit: int = 16,
    ) -> list[dict[str, Any]]:
        links: list[dict[str, Any]] = []
        seen_targets: set[str] = {iri}

        if self._has_table(conn, "cross_kg_links"):
            rows = conn.execute(
                """
                SELECT l.target_iri, l.target_kg, l.relation, l.score,
                       l.cosine, l.csls, l.sinkhorn, l.lexical, l.structural,
                       l.method, l.evidence,
                       e.label AS target_label, e.kind AS target_kind, e.local_name AS target_local
                FROM cross_kg_links l
                LEFT JOIN entities e ON e.iri = l.target_iri
                WHERE l.source_iri = ?
                ORDER BY l.score DESC
                LIMIT ?
                """,
                (iri, limit),
            ).fetchall()
            for r in rows:
                t_iri = r["target_iri"]
                if t_iri in seen_targets:
                    continue
                seen_targets.add(t_iri)
                raw_lbl = r["target_label"] or r["target_local"] or split_iri(t_iri)[1]
                links.append(
                    {
                        "target_iri": t_iri,
                        "target_label": format_label(t_iri, raw_lbl),
                        "target_kind": r["target_kind"] or "Entity",
                        "target_kg": r["target_kg"],
                        "target_kg_label": kg_label_of(r["target_kg"]),
                        "relation": r["relation"],
                        "score": round(float(r["score"]), 3),
                        "signals": {
                            "cosine": round(float(r["cosine"]), 3),
                            "csls": round(float(r["csls"]), 3),
                            "sinkhorn": round(float(r["sinkhorn"]), 3),
                            "lexical": round(float(r["lexical"]), 3),
                            "structural": round(float(r["structural"]), 3),
                        },
                        "method": r["method"],
                        "evidence": r["evidence"],
                    }
                )

        # Live structural cross-KG bridges (covers non-embedded ADM4/ADM5/Observations too)
        if len(links) < limit:
            live_candidates: list[tuple[str, str, str, str, str]] = []
            for r in conn.execute(
                """
                SELECT t.predicate, e.iri, e.label, e.kind, e.source_file
                FROM triples t
                JOIN entities e ON e.iri = t.object
                WHERE t.subject = ? AND t.is_literal = 0 AND t.predicate != ?
                LIMIT 60
                """,
                (iri, RDF_TYPE),
            ).fetchall():
                t_iri = r["iri"]
                if t_iri in seen_targets or "://" not in t_iri:
                    continue  # blank nodes are resolved by the linker, never shown as link targets
                t_kg = kg_partition_of(t_iri, r["source_file"])
                if t_kg != entity_kg:
                    live_candidates.append((t_iri, r["label"], r["kind"], t_kg, f"edge:{split_iri(r['predicate'])[1]}"))
                    seen_targets.add(t_iri)

            for r in conn.execute(
                """
                SELECT t.predicate, e.iri, e.label, e.kind, e.source_file
                FROM triples t
                JOIN entities e ON e.iri = t.subject
                WHERE t.object = ? AND t.is_literal = 0 AND t.predicate != ?
                LIMIT 60
                """,
                (iri, RDF_TYPE),
            ).fetchall():
                t_iri = r["iri"]
                if t_iri in seen_targets or "://" not in t_iri:
                    continue  # blank nodes are resolved by the linker, never shown as link targets
                t_kg = kg_partition_of(t_iri, r["source_file"])
                if t_kg != entity_kg:
                    live_candidates.append((t_iri, r["label"], r["kind"], t_kg, f"edge:inv:{split_iri(r['predicate'])[1]}"))
                    seen_targets.add(t_iri)

            for t_iri, t_label, t_kind, t_kg, ev in live_candidates:
                if len(links) >= limit:
                    break
                links.append(
                    {
                        "target_iri": t_iri,
                        "target_label": format_label(t_iri, t_label),
                        "target_kind": t_kind or "Entity",
                        "target_kg": t_kg,
                        "target_kg_label": kg_label_of(t_kg),
                        "relation": "bridge",
                        "score": 0.72,
                        "signals": {
                            "cosine": 0.0,
                            "csls": 0.0,
                            "sinkhorn": 0.0,
                            "lexical": 0.0,
                            "structural": 1.0,
                        },
                        "method": "Graph",
                        "evidence": ev,
                    }
                )

        links.sort(key=lambda x: x["score"], reverse=True)
        return links[:limit]

    def get_cross_kg_links(self, iri: str, limit: int = 16) -> list[dict[str, Any]]:
        if not self.available or not iri.strip():
            return []
        target = iri.strip()
        conn = self._connect()
        try:
            row = conn.execute("SELECT source_file FROM entities WHERE iri = ?", (target,)).fetchone()
            src_file = row["source_file"] if row else ""
            entity_kg = kg_partition_of(target, src_file)
            return self._get_cross_kg_links_conn(conn, target, entity_kg, limit=limit)
        finally:
            conn.close()

    def _fetch_linked_kgs_map(
        self,
        conn: sqlite3.Connection,
        iris: list[str],
        per_iri: int = 3,
    ) -> dict[str, list[dict[str, Any]]]:
        if not iris or not self._has_table(conn, "cross_kg_links"):
            return {}
        ph = ",".join("?" for _ in iris)
        rows = conn.execute(
            f"""
            SELECT l.source_iri, l.target_iri, l.target_kg, l.relation, l.score,
                   e.label AS target_label, e.local_name AS target_local
            FROM cross_kg_links l
            LEFT JOIN entities e ON e.iri = l.target_iri
            WHERE l.source_iri IN ({ph})
            ORDER BY l.source_iri, l.score DESC
            """,
            iris,
        ).fetchall()
        out: dict[str, list[dict[str, Any]]] = {iri: [] for iri in iris}
        for r in rows:
            src = r["source_iri"]
            if len(out[src]) >= per_iri:
                continue
            t_iri = r["target_iri"]
            raw_lbl = r["target_label"] or r["target_local"] or split_iri(t_iri)[1]
            out[src].append(
                {
                    "target_iri": t_iri,
                    "target_label": format_label(t_iri, raw_lbl),
                    "target_kg": r["target_kg"],
                    "target_kg_label": kg_label_of(r["target_kg"]),
                    "relation": r["relation"],
                    "score": round(float(r["score"]), 3),
                }
            )
        return out

    def _fetch_snippets(self, conn: sqlite3.Connection, iris: list[str]) -> dict[str, list[str]]:
        if not iris:
            return {}
        placeholders = ",".join("?" for _ in iris)
        rows = conn.execute(
            f"""
            SELECT subject, predicate, object, is_literal
            FROM triples
            WHERE subject IN ({placeholders})
            """,
            iris,
        ).fetchall()
        # Resolve blank-node objects (e.g. QB4OLAP DSD components) to the IRI they point at,
        # so snippets read "component → ADM5" instead of leaking generated bnode IDs.
        bnode_targets: dict[str, str] = {}
        bnodes = sorted({r["object"] for r in rows if not r["is_literal"] and "://" not in r["object"]})
        if bnodes:
            ph = ",".join("?" for _ in bnodes)
            for b in conn.execute(
                f"""
                SELECT subject, object FROM triples
                WHERE subject IN ({ph}) AND is_literal = 0 AND predicate != ?
                  AND object LIKE 'http%' AND object NOT LIKE 'http://purl.org/%'
                  AND object NOT LIKE 'http://www.w3.org/%'
                """,
                [*bnodes, RDF_TYPE],
            ).fetchall():
                bnode_targets.setdefault(b["subject"], b["object"])

        out: dict[str, list[str]] = {iri: [] for iri in iris}
        for r in rows:
            subj = r["subject"]
            if len(out[subj]) >= 5:
                continue
            _, pred_local = split_iri(r["predicate"])
            obj = r["object"]
            if r["is_literal"]:
                snippet = f"{pred_local}: {obj[:100]}"
            elif r["predicate"] != RDF_TYPE:
                if "://" not in obj:
                    target = bnode_targets.get(obj)
                    if not target:
                        continue
                    obj = target
                _, obj_local = split_iri(obj)
                snippet = f"{pred_local} → {obj_local}"
            else:
                continue
            if snippet not in out[subj]:
                out[subj].append(snippet)
        return out

    def search(
        self,
        query: str,
        kind: str | None = None,
        limit: int = 20,
        offset: int = 0,
        query_embedding: list[float] | None = None,
        kg: str | None = None,
        federated: bool = True,
    ) -> dict[str, Any]:
        q = query.strip()
        if not self.available or not q:
            return {
                "query": q,
                "results": [],
                "total": 0,
                "exact_iri_match": None,
                "facets": {},
                "kg_facets": [],
                "federation": {
                    "enabled": federated,
                    "matched_kgs": 0,
                    "total_kgs": 0,
                    "cross_kg_expanded": 0,
                    "strategy": "RRF + CSLS + Sinkhorn-OT",
                },
            }

        conn = self._connect()
        try:
            total_kgs = 0
            if self._has_table(conn, "kg_partitions"):
                total_kgs = int(conn.execute("SELECT COUNT(*) FROM kg_partitions").fetchone()[0])

            # Wildcard browse by kind (e.g. q="*" & kind="Dataset")
            if q == "*" and kind and kind.lower() != "all":
                rows = conn.execute(
                    "SELECT * FROM entities WHERE kind = ? COLLATE NOCASE ORDER BY local_name COLLATE NOCASE",
                    (kind,),
                ).fetchall()
                kg_counts: dict[str, int] = {}
                for r in rows:
                    r_kg = kg_partition_of(r["iri"], r["source_file"])
                    kg_counts[r_kg] = kg_counts.get(r_kg, 0) + 1
                kg_facets = [
                    {
                        "kg_id": k_id,
                        "label": kg_label_of(k_id),
                        "count": cnt,
                        "direct_count": cnt,
                        "linked_count": 0,
                    }
                    for k_id, cnt in sorted(kg_counts.items(), key=lambda kv: (-kv[1], kv[0]))
                ]
                if kg and kg.lower() != "all":
                    rows = [r for r in rows if kg_partition_of(r["iri"], r["source_file"]) == kg]
                total_kind = len(rows)
                page_rows = rows[offset : offset + limit]
                page_iris = [r["iri"] for r in page_rows]
                snippets_map = self._fetch_snippets(conn, page_iris)
                linked_map = self._fetch_linked_kgs_map(conn, page_iris, per_iri=3)
                return {
                    "query": q,
                    "results": [
                        {
                            "iri": r["iri"],
                            "local_name": r["local_name"],
                            "label": format_label(r["iri"], r["label"]),
                            "kind": r["kind"],
                            "namespace": r["namespace"],
                            "source_file": r["source_file"],
                            "kg_id": kg_partition_of(r["iri"], r["source_file"]),
                            "kg_label": kg_label_of(kg_partition_of(r["iri"], r["source_file"])),
                            "triple_count": r["triple_count"],
                            "match_type": "browse",
                            "score": 100.0,
                            "snippets": snippets_map.get(r["iri"], []),
                            "linked_kgs": linked_map.get(r["iri"], []),
                        }
                        for r in page_rows
                    ],
                    "total": int(total_kind),
                    "exact_iri_match": None,
                    "facets": {kind: int(total_kind)} if total_kind else {},
                    "kg_facets": kg_facets,
                    "federation": {
                        "enabled": federated,
                        "matched_kgs": len(kg_facets),
                        "total_kgs": total_kgs,
                        "cross_kg_expanded": 0,
                        "strategy": "RRF + CSLS + Sinkhorn-OT",
                    },
                }

            scored: dict[str, tuple[float, sqlite3.Row, str]] = {}
            lex_ranks: dict[str, int] = {}
            fts_ranks: dict[str, int] = {}
            sem_ranks: dict[str, int] = {}
            xkg_ranks: dict[str, int] = {}
            via_links: dict[str, dict[str, Any]] = {}

            def add_row(row: sqlite3.Row, score: float, reason: str) -> None:
                iri = row["iri"]
                prev = scored.get(iri)
                if prev is None or score > prev[0]:
                    scored[iri] = (score, row, reason)

            # 1. Exact IRI match
            exact_row = conn.execute("SELECT * FROM entities WHERE iri = ?", (q,)).fetchone()
            exact_iri_match: str | None = None
            if exact_row:
                exact_iri_match = exact_row["iri"]
                add_row(exact_row, 1000.0, "exact_iri")
                lex_ranks[exact_iri_match] = 1

            # 2. IRI prefix / fragment / local_name match
            looks_like_iri = "://" in q or "#" in q or "/" in q
            like_prefix = f"{q}%"
            like_sub = f"%{q}%"

            if looks_like_iri:
                rows = conn.execute(
                    "SELECT * FROM entities WHERE iri LIKE ? ORDER BY triple_count DESC LIMIT 80",
                    (like_prefix,),
                ).fetchall()
                for idx, r in enumerate(rows, start=1):
                    add_row(r, 820.0, "iri_prefix")
                    lex_ranks.setdefault(r["iri"], idx)

                if len(rows) < 40:
                    rows = conn.execute(
                        "SELECT * FROM entities WHERE iri LIKE ? ORDER BY triple_count DESC LIMIT 80",
                        (like_sub,),
                    ).fetchall()
                    for idx, r in enumerate(rows, start=len(lex_ranks) + 1):
                        add_row(r, 680.0, "iri_fragment")
                        lex_ranks.setdefault(r["iri"], idx)
            else:
                for sql_pat, base_score, reason in (
                    ("SELECT * FROM entities WHERE local_name = ? COLLATE NOCASE ORDER BY triple_count DESC LIMIT 40", 780.0, "local_exact"),
                    ("SELECT * FROM entities WHERE label = ? COLLATE NOCASE ORDER BY triple_count DESC LIMIT 40", 760.0, "label_exact"),
                    ("SELECT * FROM entities WHERE local_name LIKE ? COLLATE NOCASE ORDER BY triple_count DESC LIMIT 80", 620.0, "local_prefix"),
                    ("SELECT * FROM entities WHERE label LIKE ? COLLATE NOCASE ORDER BY triple_count DESC LIMIT 80", 600.0, "label_prefix"),
                ):
                    param = q if "exact" in reason else like_prefix
                    rows = conn.execute(sql_pat, (param,)).fetchall()
                    for r in rows:
                        add_row(r, base_score, reason)
                        if r["iri"] not in lex_ranks:
                            lex_ranks[r["iri"]] = len(lex_ranks) + 1

            # 3. FTS5 BM25 match
            fts_q = sanitize_fts_query(q)
            if fts_q:
                try:
                    fts_rows = conn.execute(
                        """
                        SELECT e.*, bm25(entities_fts, 4.0, 5.0, 6.0, 2.0, 1.0, 1.5) AS rank
                        FROM entities_fts
                        JOIN entities e ON e.iri = entities_fts.iri
                        WHERE entities_fts MATCH ?
                        ORDER BY rank
                        LIMIT 250
                        """,
                        (fts_q,),
                    ).fetchall()
                    for idx, r in enumerate(fts_rows, start=1):
                        # bm25 returns negative numbers where more negative = better
                        bm25_score = max(10.0, min(500.0, 250.0 - float(r["rank"]) * 15.0))
                        add_row(r, bm25_score, "fts")
                        fts_ranks.setdefault(r["iri"], idx)
                except sqlite3.OperationalError:
                    pass

            # 4. Tier 4 — Semantic vector search (qwen3-embedding:8b cosine similarity)
            if query_embedding and not looks_like_iri:
                sem_hits = self.vector_search(query_embedding, top_k=40, min_cosine=0.42)
                missing_iris = [iri for iri, _ in sem_hits if iri not in scored]
                missing_rows: dict[str, sqlite3.Row] = {}
                if missing_iris:
                    ph = ",".join("?" for _ in missing_iris)
                    for mr in conn.execute(f"SELECT * FROM entities WHERE iri IN ({ph})", missing_iris).fetchall():
                        missing_rows[mr["iri"]] = mr
                for idx, (iri, cos) in enumerate(sem_hits, start=1):
                    sem_ranks.setdefault(iri, idx)
                    norm_cos = max(0.0, min(1.0, (cos - 0.42) / 0.58))
                    sem_score = 150.0 + norm_cos * 330.0
                    prev = scored.get(iri)
                    if prev is not None:
                        prev_score, prev_row, prev_reason = prev
                        # Hybrid agreement boost for candidates matched both lexically and semantically
                        if prev_reason == "fts":
                            scored[iri] = (prev_score + 45.0 * cos, prev_row, "hybrid")
                        elif prev_reason != "exact_iri":
                            scored[iri] = (prev_score + 30.0 * cos, prev_row, prev_reason)
                    elif iri in missing_rows:
                        scored[iri] = (sem_score, missing_rows[iri], "semantic")

            # 5. Cross-KG Link Expansion (Federated Retrieval across sub-KGs)
            cross_kg_expanded = 0
            if (
                federated
                and not looks_like_iri
                and q != "*"
                and scored
                and self._has_table(conn, "cross_kg_links")
            ):
                top_seeds = sorted(scored.values(), key=lambda item: item[0], reverse=True)[:8]
                seed_iris = [item[1]["iri"] for item in top_seeds]
                seed_meta = {
                    item[1]["iri"]: (
                        format_label(item[1]["iri"], item[1]["label"]),
                        kg_partition_of(item[1]["iri"], item[1]["source_file"]),
                    )
                    for item in top_seeds
                }
                ph = ",".join("?" for _ in seed_iris)
                link_rows = conn.execute(
                    f"""
                    SELECT source_iri, target_iri, source_kg, target_kg, relation, score
                    FROM cross_kg_links
                    WHERE source_iri IN ({ph}) AND score >= 0.36
                    ORDER BY score DESC
                    LIMIT 80
                    """,
                    seed_iris,
                ).fetchall()
                missing_targets = list(
                    dict.fromkeys(r["target_iri"] for r in link_rows if r["target_iri"] not in scored)
                )
                target_rows_map: dict[str, sqlite3.Row] = {}
                if missing_targets:
                    tph = ",".join("?" for _ in missing_targets)
                    for tr in conn.execute(
                        f"SELECT * FROM entities WHERE iri IN ({tph})", missing_targets
                    ).fetchall():
                        target_rows_map[tr["iri"]] = tr

                for lr in link_rows:
                    src_iri = lr["source_iri"]
                    dst_iri = lr["target_iri"]
                    link_score = float(lr["score"])
                    seed_label, seed_kg = seed_meta.get(src_iri, (split_iri(src_iri)[1], lr["source_kg"]))
                    if lr["target_kg"] == seed_kg:
                        continue
                    prev = scored.get(dst_iri)
                    if prev is not None:
                        prev_score, prev_row, prev_reason = prev
                        if prev_reason != "exact_iri":
                            scored[dst_iri] = (prev_score + 18.0 * link_score, prev_row, prev_reason)
                            xkg_ranks.setdefault(dst_iri, len(xkg_ranks) + 1)
                    elif dst_iri in target_rows_map:
                        exp_score = min(440.0, 140.0 + link_score * 260.0)
                        scored[dst_iri] = (exp_score, target_rows_map[dst_iri], "cross_kg")
                        xkg_ranks.setdefault(dst_iri, len(xkg_ranks) + 1)
                        via_links[dst_iri] = {
                            "source_iri": src_iri,
                            "source_label": seed_label,
                            "source_kg": seed_kg,
                            "source_kg_label": kg_label_of(seed_kg),
                            "relation": lr["relation"],
                            "score": round(link_score, 3),
                        }
                        cross_kg_expanded += 1

            # Sort with slight boost for schema entities (Class/Property/Dataset) + RRF (k=60)
            kind_boost = {
                "Class": 35.0,
                "Property": 30.0,
                "Dataset": 28.0,
                "LevelMember": 12.0,
                "Entity": 5.0,
                "Observation": 0.0,
            }
            rrf_k = 60.0

            def rank_key(item: tuple[float, sqlite3.Row, str]) -> tuple[float, int]:
                score, row, reason = item
                iri = row["iri"]
                if reason == "exact_iri":
                    return (1000.0 + kind_boost.get(row["kind"], 0.0) + 100.0, row["triple_count"])
                rrf_sum = 0.0
                for rm in (lex_ranks, fts_ranks, sem_ranks, xkg_ranks):
                    r_val = rm.get(iri)
                    if r_val is not None:
                        rrf_sum += 1.0 / (rrf_k + r_val)
                # Gentle RRF fusion bonus (capped ~40 pts) preserves exact/prefix/pure-semantic orderings
                rrf_bonus = rrf_sum * 600.0
                return (score + kind_boost.get(row["kind"], 0.0) + rrf_bonus, row["triple_count"])

            ranked = sorted(scored.values(), key=rank_key, reverse=True)

            # Compute kind facets across all matched candidates before filtering
            facets: dict[str, int] = {}
            for _, row, _ in ranked:
                k = row["kind"]
                facets[k] = facets.get(k, 0) + 1

            if kind and kind.lower() != "all":
                ranked = [item for item in ranked if item[1]["kind"].lower() == kind.lower()]

            # Compute KG partition facets before optional `kg` filter
            kg_direct: dict[str, int] = {}
            kg_linked: dict[str, int] = {}
            for _, row, reason in ranked:
                r_kg = kg_partition_of(row["iri"], row["source_file"])
                if reason == "cross_kg":
                    kg_linked[r_kg] = kg_linked.get(r_kg, 0) + 1
                else:
                    kg_direct[r_kg] = kg_direct.get(r_kg, 0) + 1
            all_matched_kgs = set(kg_direct.keys()) | set(kg_linked.keys())
            kg_facets = [
                {
                    "kg_id": k_id,
                    "label": kg_label_of(k_id),
                    "count": kg_direct.get(k_id, 0) + kg_linked.get(k_id, 0),
                    "direct_count": kg_direct.get(k_id, 0),
                    "linked_count": kg_linked.get(k_id, 0),
                }
                for k_id in all_matched_kgs
            ]
            kg_facets.sort(
                key=lambda x: (x["direct_count"] > 0, x["count"], x["direct_count"]),
                reverse=True,
            )

            if kg and kg.lower() != "all":
                ranked = [
                    item
                    for item in ranked
                    if kg_partition_of(item[1]["iri"], item[1]["source_file"]) == kg
                ]

            total = len(ranked)
            page = ranked[offset : offset + limit]
            page_iris = [item[1]["iri"] for item in page]
            snippets_map = self._fetch_snippets(conn, page_iris)
            linked_map = self._fetch_linked_kgs_map(conn, page_iris, per_iri=3)

            results = []
            for score, row, reason in page:
                r_iri = row["iri"]
                r_kg = kg_partition_of(r_iri, row["source_file"])
                entry: dict[str, Any] = {
                    "iri": r_iri,
                    "local_name": row["local_name"],
                    "label": format_label(r_iri, row["label"]),
                    "kind": row["kind"],
                    "namespace": row["namespace"],
                    "source_file": row["source_file"],
                    "kg_id": r_kg,
                    "kg_label": kg_label_of(r_kg),
                    "triple_count": row["triple_count"],
                    "match_type": reason,
                    "score": round(score, 1),
                    "snippets": snippets_map.get(r_iri, []),
                    "linked_kgs": linked_map.get(r_iri, []),
                }
                if r_iri in via_links:
                    entry["via_link"] = via_links[r_iri]
                results.append(entry)

            ordered_facets = {k: facets[k] for k in KIND_ORDER if k in facets}
            return {
                "query": q,
                "results": results,
                "total": total,
                "exact_iri_match": exact_iri_match,
                "facets": ordered_facets,
                "kg_facets": kg_facets,
                "federation": {
                    "enabled": federated,
                    "matched_kgs": len(kg_facets),
                    "total_kgs": total_kgs,
                    "cross_kg_expanded": cross_kg_expanded,
                    "strategy": "RRF + CSLS + Sinkhorn-OT",
                },
            }
        finally:
            conn.close()

    def suggest(self, prefix: str, limit: int = 8) -> list[dict[str, Any]]:
        q = prefix.strip()
        if not self.available or not q:
            return []
        conn = self._connect()
        try:
            seen: set[str] = set()
            out: list[dict[str, Any]] = []

            def push(rows: list[sqlite3.Row], match_type: str) -> None:
                for r in rows:
                    iri = r["iri"]
                    if iri in seen:
                        continue
                    seen.add(iri)
                    out.append(
                        {
                            "iri": iri,
                            "local_name": r["local_name"],
                            "label": r["label"],
                            "kind": r["kind"],
                            "namespace": r["namespace"],
                            "match_type": match_type,
                        }
                    )
                    if len(out) >= limit:
                        return

            if "://" in q or "#" in q or "/" in q:
                rows = conn.execute(
                    "SELECT iri, local_name, label, kind, namespace FROM entities WHERE iri LIKE ? ORDER BY triple_count DESC LIMIT ?",
                    (f"{q}%", limit),
                ).fetchall()
                push(rows, "iri_prefix")
                if len(out) < limit:
                    rows = conn.execute(
                        "SELECT iri, local_name, label, kind, namespace FROM entities WHERE iri LIKE ? ORDER BY triple_count DESC LIMIT ?",
                        (f"%{q}%", limit),
                    ).fetchall()
                    push(rows, "iri_fragment")
            else:
                rows = conn.execute(
                    "SELECT iri, local_name, label, kind, namespace FROM entities WHERE local_name LIKE ? COLLATE NOCASE ORDER BY CASE WHEN kind IN ('Class','Property','Dataset') THEN 0 ELSE 1 END, triple_count DESC LIMIT ?",
                    (f"{q}%", limit),
                ).fetchall()
                push(rows, "local_prefix")
                if len(out) < limit:
                    rows = conn.execute(
                        "SELECT iri, local_name, label, kind, namespace FROM entities WHERE label LIKE ? COLLATE NOCASE ORDER BY CASE WHEN kind IN ('Class','Property','Dataset') THEN 0 ELSE 1 END, triple_count DESC LIMIT ?",
                        (f"{q}%", limit),
                    ).fetchall()
                    push(rows, "label_prefix")
                if len(out) < limit:
                    fts_q = sanitize_fts_query(q)
                    if fts_q:
                        try:
                            rows = conn.execute(
                                """
                                SELECT e.iri, e.local_name, e.label, e.kind, e.namespace
                                FROM entities_fts
                                JOIN entities e ON e.iri = entities_fts.iri
                                WHERE entities_fts MATCH ?
                                ORDER BY bm25(entities_fts, 4.0, 5.0, 6.0, 2.0, 1.0, 1.5)
                                LIMIT ?
                                """,
                                (fts_q, limit),
                            ).fetchall()
                            push(rows, "fts")
                        except sqlite3.OperationalError:
                            pass
            return out[:limit]
        finally:
            conn.close()

    def get_entity(self, iri: str, limit_triples: int = 100) -> dict[str, Any] | None:
        if not self.available or not iri.strip():
            return None
        target = iri.strip()
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM entities WHERE iri = ?", (target,)).fetchone()
            out_rows = conn.execute(
                "SELECT predicate, object, is_literal, source_file FROM triples WHERE subject = ? LIMIT ?",
                (target, limit_triples),
            ).fetchall()
            in_rows = conn.execute(
                "SELECT subject, predicate, source_file FROM triples WHERE is_literal = 0 AND object = ? LIMIT ?",
                (target, limit_triples),
            ).fetchall()

            # Most records are only in the compact store, so the index knows nothing about them.
            record = None if out_rows else self._observations.record(target)
            if record:
                out_rows = [
                    {"predicate": p, "object": o, "is_literal": lit, "source_file": record[0]} for p, o, lit in record[1]
                ][:limit_triples]
            stored = self._observations.references(target, limit_triples)
            stored_iris = {subject for subject, _, _ in stored}
            if stored:
                # Keep the index's other references, then records from every dataset.
                others = [r for r in in_rows if r["subject"] not in stored_iris]
                records = [{"subject": s, "predicate": p, "source_file": f} for s, p, f in stored]
                in_rows = (others[: limit_triples // 2] + records)[:limit_triples]

            if row is None and not out_rows and not in_rows:
                return None

            # Resolve labels for neighbor IRIs in one batch
            neighbor_iris: set[str] = set()
            for r in out_rows:
                if not r["is_literal"]:
                    neighbor_iris.add(r["object"])
            for r in in_rows:
                neighbor_iris.add(r["subject"])

            label_map: dict[str, tuple[str, str]] = {}
            if neighbor_iris:
                iris_list = list(neighbor_iris)[:400]
                placeholders = ",".join("?" for _ in iris_list)
                n_rows = conn.execute(
                    f"SELECT iri, label, kind FROM entities WHERE iri IN ({placeholders})",
                    iris_list,
                ).fetchall()
                for nr in n_rows:
                    label_map[nr["iri"]] = (nr["label"], nr["kind"])
            for subject in stored_iris - label_map.keys():
                label_map[subject] = (humanize_local(split_iri(subject)[1]), "Observation")

            types: list[dict[str, str]] = []
            outgoing: list[dict[str, Any]] = []
            seen_out: set[tuple[str, str, int]] = set()
            for r in out_rows:
                pred = r["predicate"]
                _, pred_local = split_iri(pred)
                obj = r["object"]
                is_lit = bool(r["is_literal"])
                dedup_key = (pred, obj, 1 if is_lit else 0)
                if dedup_key in seen_out:
                    continue
                seen_out.add(dedup_key)
                if not is_lit and pred == RDF_TYPE:
                    obj_label, _ = label_map.get(obj, (split_iri(obj)[1], "Class"))
                    types.append({"iri": obj, "label": obj_label})
                if is_lit:
                    outgoing.append(
                        {
                            "predicate": pred,
                            "predicate_label": pred_local,
                            "object": obj,
                            "object_label": obj,
                            "is_literal": True,
                            "object_kind": None,
                            "source_file": r["source_file"],
                        }
                    )
                else:
                    obj_label, obj_kind = label_map.get(obj, (split_iri(obj)[1], "Entity"))
                    outgoing.append(
                        {
                            "predicate": pred,
                            "predicate_label": pred_local,
                            "object": obj,
                            "object_label": format_label(obj, obj_label),
                            "is_literal": False,
                            "object_kind": obj_kind,
                            "source_file": r["source_file"],
                        }
                    )

            incoming: list[dict[str, Any]] = []
            seen_in: set[tuple[str, str]] = set()
            for r in in_rows:
                subj = r["subject"]
                pred = r["predicate"]
                in_key = (subj, pred)
                if in_key in seen_in:
                    continue
                seen_in.add(in_key)
                _, pred_local = split_iri(pred)
                subj_label, subj_kind = label_map.get(subj, (split_iri(subj)[1], "Entity"))
                incoming.append(
                    {
                        "subject": subj,
                        "subject_label": format_label(subj, subj_label),
                        "subject_kind": subj_kind,
                        "predicate": pred,
                        "predicate_label": pred_local,
                        "source_file": r["source_file"],
                    }
                )

            ns, local = split_iri(target)
            raw_entity_label = row["label"] if row else humanize_local(local) if record else local
            source_file = row["source_file"] if row else (out_rows[0]["source_file"] if out_rows else "")
            kg_id = kg_partition_of(target, source_file)
            kg_label = kg_label_of(kg_id)
            entity_info = {
                "iri": target,
                "local_name": row["local_name"] if row else local,
                "label": format_label(target, raw_entity_label),
                "kind": row["kind"] if row else "Observation" if record else "Entity",
                "namespace": row["namespace"] if row else ns,
                "source_file": source_file,
                "kg_id": kg_id,
                "kg_label": kg_label,
                "triple_count": row["triple_count"] if row else len(out_rows),
            }

            cross_kg_links = self._get_cross_kg_links_conn(conn, target, kg_id, limit=16)

            # Build compact 3D neighborhood graph for Three.js EntityGraph3D
            nodes: dict[str, dict[str, Any]] = {
                target: {
                    "id": target,
                    "label": entity_info["label"],
                    "kind": entity_info["kind"],
                    "is_center": True,
                    "kg_label": kg_label,
                }
            }
            edges: list[dict[str, Any]] = []
            for item in outgoing:
                if item["is_literal"]:
                    continue
                if len(nodes) >= 22:
                    break
                obj = item["object"]
                if obj not in nodes:
                    nodes[obj] = {
                        "id": obj,
                        "label": item["object_label"],
                        "kind": item["object_kind"] or "Entity",
                        "is_center": False,
                    }
                edges.append({"source": target, "target": obj, "label": item["predicate_label"], "direction": "out"})

            for item in incoming:
                if len(nodes) >= 30:
                    break
                subj = item["subject"]
                if subj not in nodes:
                    nodes[subj] = {
                        "id": subj,
                        "label": item["subject_label"],
                        "kind": item["subject_kind"] or "Entity",
                        "is_center": False,
                    }
                edges.append({"source": subj, "target": target, "label": item["predicate_label"], "direction": "in"})

            # Inject top 6 cross-KG aligned nodes/edges into 3D graph
            existing_edge_pairs = {(e["source"], e["target"]) for e in edges}
            for lnk in cross_kg_links[:6]:
                t_iri = lnk["target_iri"]
                if t_iri not in nodes:
                    nodes[t_iri] = {
                        "id": t_iri,
                        "label": lnk["target_label"],
                        "kind": lnk["target_kind"],
                        "is_center": False,
                        "is_cross_kg": True,
                        "kg_label": lnk["target_kg_label"],
                    }
                else:
                    nodes[t_iri]["is_cross_kg"] = True
                    nodes[t_iri]["kg_label"] = lnk["target_kg_label"]
                if (target, t_iri) not in existing_edge_pairs:
                    edges.append(
                        {
                            "source": target,
                            "target": t_iri,
                            "label": lnk["relation"],
                            "direction": "out",
                            "is_cross_kg": True,
                            "relation": lnk["relation"],
                        }
                    )
                    existing_edge_pairs.add((target, t_iri))

            return {
                **entity_info,
                "types": types,
                "outgoing": outgoing,
                "incoming": incoming,
                "cross_kg_links": cross_kg_links,
                "graph": {"nodes": list(nodes.values()), "edges": edges},
            }
        finally:
            conn.close()

    def search_triples(self, query: str, limit: int = 50) -> list[dict[str, Any]]:
        q = query.strip()
        if not self.available or not q:
            return []
        conn = self._connect()
        try:
            pattern = f"%{q}%"
            rows = conn.execute(
                """
                SELECT subject, predicate, object, is_literal, source_file
                FROM triples
                WHERE subject LIKE ? OR predicate LIKE ? OR object LIKE ?
                LIMIT ?
                """,
                (pattern, pattern, pattern, limit),
            ).fetchall()
            return [
                {
                    "subject": r["subject"],
                    "subject_label": split_iri(r["subject"])[1],
                    "predicate": r["predicate"],
                    "predicate_label": split_iri(r["predicate"])[1],
                    "object": r["object"],
                    "object_label": r["object"] if r["is_literal"] else split_iri(r["object"])[1],
                    "is_literal": bool(r["is_literal"]),
                    "source_file": r["source_file"],
                }
                for r in rows
            ]
        finally:
            conn.close()
