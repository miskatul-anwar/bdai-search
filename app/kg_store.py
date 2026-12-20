"""Read-only SQLite + FTS5 Knowledge Graph store with IRI matching and 3D graph payloads."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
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


def sanitize_fts_query(raw: str) -> str:
    """Turn arbitrary text (including IRIs with :, /, #, -) into safe FTS5 token queries."""
    tokens = FTS_TOKEN_RE.findall(raw)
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
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path

    @property
    def available(self) -> bool:
        return self._db_path.exists()

    def _connect(self) -> sqlite3.Connection:
        uri = f"file:{self._db_path.resolve()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def get_stats(self) -> dict[str, Any]:
        if not self.available:
            return {"indexed": False, "db_path": str(self._db_path)}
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
            }
        finally:
            conn.close()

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
        out: dict[str, list[str]] = {iri: [] for iri in iris}
        for r in rows:
            subj = r["subject"]
            if len(out[subj]) >= 5:
                continue
            _, pred_local = split_iri(r["predicate"])
            obj = r["object"]
            if r["is_literal"]:
                out[subj].append(f"{pred_local}: {obj[:100]}")
            elif r["predicate"] != RDF_TYPE:
                _, obj_local = split_iri(obj)
                out[subj].append(f"{pred_local} → {obj_local}")
        return out

    def search(
        self,
        query: str,
        kind: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        q = query.strip()
        if not self.available or not q:
            return {"query": q, "results": [], "total": 0, "exact_iri_match": None, "facets": {}}

        conn = self._connect()
        try:
            scored: dict[str, tuple[float, sqlite3.Row, str]] = {}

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

            # 2. IRI prefix / fragment / local_name match
            looks_like_iri = "://" in q or "#" in q or "/" in q
            like_prefix = f"{q}%"
            like_sub = f"%{q}%"

            if looks_like_iri:
                rows = conn.execute(
                    "SELECT * FROM entities WHERE iri LIKE ? ORDER BY triple_count DESC LIMIT 80",
                    (like_prefix,),
                ).fetchall()
                for r in rows:
                    add_row(r, 820.0, "iri_prefix")

                if len(rows) < 40:
                    rows = conn.execute(
                        "SELECT * FROM entities WHERE iri LIKE ? ORDER BY triple_count DESC LIMIT 80",
                        (like_sub,),
                    ).fetchall()
                    for r in rows:
                        add_row(r, 680.0, "iri_fragment")
            else:
                rows = conn.execute(
                    "SELECT * FROM entities WHERE local_name = ? COLLATE NOCASE ORDER BY triple_count DESC LIMIT 40",
                    (q,),
                ).fetchall()
                for r in rows:
                    add_row(r, 780.0, "local_exact")

                rows = conn.execute(
                    "SELECT * FROM entities WHERE label = ? COLLATE NOCASE ORDER BY triple_count DESC LIMIT 40",
                    (q,),
                ).fetchall()
                for r in rows:
                    add_row(r, 760.0, "label_exact")

                rows = conn.execute(
                    "SELECT * FROM entities WHERE local_name LIKE ? COLLATE NOCASE ORDER BY triple_count DESC LIMIT 80",
                    (like_prefix,),
                ).fetchall()
                for r in rows:
                    add_row(r, 620.0, "local_prefix")

                rows = conn.execute(
                    "SELECT * FROM entities WHERE label LIKE ? COLLATE NOCASE ORDER BY triple_count DESC LIMIT 80",
                    (like_prefix,),
                ).fetchall()
                for r in rows:
                    add_row(r, 600.0, "label_prefix")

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
                    for r in fts_rows:
                        # bm25 returns negative numbers where more negative = better
                        bm25_score = max(10.0, min(500.0, 250.0 - float(r["rank"]) * 15.0))
                        add_row(r, bm25_score, "fts")
                except sqlite3.OperationalError:
                    pass

            # Sort with slight boost for schema entities (Class/Property/Dataset) on ties
            kind_boost = {
                "Class": 35.0,
                "Property": 30.0,
                "Dataset": 28.0,
                "LevelMember": 12.0,
                "Entity": 5.0,
                "Observation": 0.0,
            }
            ranked = sorted(
                scored.values(),
                key=lambda item: (item[0] + kind_boost.get(item[1]["kind"], 0.0), item[1]["triple_count"]),
                reverse=True,
            )

            # Compute facets across all matched candidates before kind filtering
            facets: dict[str, int] = {}
            for _, row, _ in ranked:
                k = row["kind"]
                facets[k] = facets.get(k, 0) + 1

            if kind and kind.lower() != "all":
                ranked = [item for item in ranked if item[1]["kind"].lower() == kind.lower()]

            total = len(ranked)
            page = ranked[offset : offset + limit]
            page_iris = [item[1]["iri"] for item in page]
            snippets_map = self._fetch_snippets(conn, page_iris)

            results = [
                {
                    "iri": row["iri"],
                    "local_name": row["local_name"],
                    "label": row["label"],
                    "kind": row["kind"],
                    "namespace": row["namespace"],
                    "source_file": row["source_file"],
                    "triple_count": row["triple_count"],
                    "match_type": reason,
                    "score": round(score, 1),
                    "snippets": snippets_map.get(row["iri"], []),
                }
                for score, row, reason in page
            ]

            ordered_facets = {k: facets[k] for k in KIND_ORDER if k in facets}
            return {
                "query": q,
                "results": results,
                "total": total,
                "exact_iri_match": exact_iri_match,
                "facets": ordered_facets,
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
            raw_entity_label = row["label"] if row else local
            entity_info = {
                "iri": target,
                "local_name": row["local_name"] if row else local,
                "label": format_label(target, raw_entity_label),
                "kind": row["kind"] if row else "Entity",
                "namespace": row["namespace"] if row else ns,
                "source_file": row["source_file"] if row else (out_rows[0]["source_file"] if out_rows else ""),
                "triple_count": row["triple_count"] if row else len(out_rows),
            }

            # Build compact 3D neighborhood graph for Three.js EntityGraph3D
            nodes: dict[str, dict[str, Any]] = {
                target: {
                    "id": target,
                    "label": entity_info["label"],
                    "kind": entity_info["kind"],
                    "is_center": True,
                }
            }
            edges: list[dict[str, str]] = []
            for item in outgoing:
                if item["is_literal"]:
                    continue
                if len(nodes) >= 24:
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
                if len(nodes) >= 34:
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

            return {
                **entity_info,
                "types": types,
                "outgoing": outgoing,
                "incoming": incoming,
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
