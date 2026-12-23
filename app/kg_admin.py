"""KG management: ingest, validate, diff, upsert/patch/replace/delete, changesets, revert,
incremental embedding and incremental linking into the cross-KG web.

Writes go to the same SQLite index that `KGStore` reads (read-only, per-call connections), so
changes become searchable as soon as a changeset commits. The changeset log lives in a sidecar
SQLite file (`KG_ADMIN_DB_PATH`), attached to the write connection so a changeset and its log
commit together. Because the log is a sidecar, a full re-index (`scripts/index_kg.py`) wipes the
admin edits from the index but not the log: `replay_changesets()` puts them back.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable

import numpy as np

from app.kg_linker import kg_partition_of
from scripts.index_kg import (
    KIND_MAP,
    KIND_PRIORITY,
    PASSAGE_SOURCE_GLOB,
    PASSAGE_TEXT,
    PASSAGE_TEXT_LIMIT,
    PUBLIC_IRI_BASE,
    RDF_TYPE,
    RDFS_LABEL,
    SOURCE_IRI_BASE,
    humanize_local,
    label_rank,
    make_rebaser,
    pick_label_priority,
    split_iri,
)

# (subject, predicate, object, is_literal)
Triple = tuple[str, str, str, int]
# (predicate, object, is_literal) for one subject
PO = tuple[str, str, int]

MODES = ("merge", "patch", "replace", "sync", "delete")
MODE_HELP = {
    "merge": "Add the input triples to the existing web; never removes anything.",
    "patch": "For every (subject, predicate) in the input, replace the existing values with the input's.",
    "replace": "Replace every input subject's outgoing triples with exactly the input's, whichever file they came from.",
    "sync": "Make one source file's contribution (source_file) equal the input: triples from that file that are "
    "missing from the input are removed (also for subjects the input no longer mentions); triples from other "
    "files are left alone. Use it to re-upload a new version of a file.",
    "delete": "Remove the input triples that exist.",
}

FORMAT_ALIASES = {
    "turtle": "turtle",
    "ttl": "turtle",
    "nt": "nt",
    "ntriples": "nt",
    "n-triples": "nt",
    "nquads": "nquads",
    "nq": "nquads",
    "trig": "trig",
    "n3": "n3",
    "jsonld": "json-ld",
    "json-ld": "json-ld",
    "rdfxml": "xml",
    "rdf/xml": "xml",
    "rdf": "xml",
    "owl": "xml",
    "xml": "xml",
    "json": "simple",
    "simple": "simple",
}

COMMON_PREFIXES = {
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
    "owl": "http://www.w3.org/2002/07/owl#",
    "xsd": "http://www.w3.org/2001/XMLSchema#",
    "skos": "http://www.w3.org/2004/02/skos/core#",
    "dct": "http://purl.org/dc/terms/",
    "qb": "http://purl.org/linked-data/cube#",
    "qb4o": "http://purl.org/qb4olap/cubes#",
    "foaf": "http://xmlns.com/foaf/0.1/",
    "schema": "https://schema.org/",
    "bdai": PUBLIC_IRI_BASE,
}

MAX_DETAIL_ENTITIES = 500
MAX_DETAIL_TRIPLES = 200
MAX_INPUT_TRIPLES = 500_000
EMBED_BATCH = 16
EMBED_EXCLUDED_SOURCES = ("dimensions/geography/abox/ADM4.ttl", "dimensions/geography/abox/ADM5.ttl")
_SQL_CHUNK = 400
_ABSOLUTE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")


class KGAdminError(ValueError):
    """Bad input or a request that cannot be applied (maps to HTTP 4xx)."""


class KGConflictError(KGAdminError):
    """A request that conflicts with the current state (maps to HTTP 409)."""


# --------------------------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------------------------


@dataclass
class ParsedInput:
    format: str
    triples: list[Triple]
    warnings: list[str] = field(default_factory=list)

    def by_subject(self) -> dict[str, list[PO]]:
        out: dict[str, list[PO]] = {}
        seen: set[Triple] = set()
        for t in self.triples:
            if t in seen:
                continue
            seen.add(t)
            out.setdefault(t[0], []).append((t[1], t[2], t[3]))
        return out


def detect_format(content: str, fmt: str | None = None, filename: str | None = None) -> str:
    if fmt:
        key = fmt.strip().lower()
        if key not in FORMAT_ALIASES:
            raise KGAdminError(f"Unsupported format '{fmt}'. Use one of: {sorted(set(FORMAT_ALIASES))}")
        return FORMAT_ALIASES[key]
    if filename and "." in filename:
        ext = filename.rsplit(".", 1)[1].lower()
        if ext in FORMAT_ALIASES:
            return FORMAT_ALIASES[ext]
    head = content.lstrip()[:2000]
    if head.startswith(("{", "[")):
        return "json-ld" if "@context" in head or '"@id"' in head else "simple"
    if head.startswith("<?xml") or head.startswith("<rdf:RDF"):
        return "xml"
    return "turtle"


def _is_absolute(term: str) -> bool:
    return term.startswith("_:") or bool(_ABSOLUTE_RE.match(term))


def _is_bnode(term: str) -> bool:
    return term.startswith("_:") or not _ABSOLUTE_RE.match(term)


def _expand(term: str, prefixes: dict[str, str]) -> str:
    term = term.strip()
    if term.startswith("<") and term.endswith(">"):
        return term[1:-1]
    if "://" in term or term.startswith(("urn:", "_:")):
        return term
    if ":" in term:
        pfx, local = term.split(":", 1)
        if pfx in prefixes:
            return prefixes[pfx] + local
    return term


def _literal_text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _parse_simple(content: str) -> tuple[list[Triple], list[str]]:
    """Parse the simple JSON entity format.

    {
      "prefixes": {"ex": "https://example.org/"},          # optional, merged with COMMON_PREFIXES
      "entities": [
        {
          "iri": "bdai:dimensions/sex/abox/Sex#9",
          "label": "Other",                                # -> rdfs:label literal
          "type": "qb4o:LevelMember",                      # or a list -> rdf:type
          "properties": {
            "skos:altLabel": ["Third gender", "Hijra"],    # strings are literals
            "qb4o:memberOf": {"iri": "bdai:..."}           # {"iri"|"@id": ...} is an IRI
          }
        }
      ]
    }
    A bare entity object or a bare list of entities is accepted too.
    """
    try:
        doc = json.loads(content)
    except json.JSONDecodeError as exc:
        raise KGAdminError(f"Invalid JSON: {exc}") from exc

    prefixes = dict(COMMON_PREFIXES)
    if isinstance(doc, dict) and isinstance(doc.get("prefixes"), dict):
        prefixes.update({str(k): str(v) for k, v in doc["prefixes"].items()})
    if isinstance(doc, list):
        entities = doc
    elif isinstance(doc, dict) and "entities" in doc:
        entities = doc["entities"]
    elif isinstance(doc, dict) and "iri" in doc:
        entities = [doc]
    else:
        raise KGAdminError("Simple JSON needs an 'entities' list, a list of entities, or one entity with 'iri'.")
    if not isinstance(entities, list):
        raise KGAdminError("'entities' must be a list.")

    triples: list[Triple] = []
    warnings: list[str] = []
    for idx, ent in enumerate(entities):
        if not isinstance(ent, dict) or not ent.get("iri"):
            raise KGAdminError(f"Entity #{idx} needs an 'iri'.")
        s = _expand(str(ent["iri"]), prefixes)
        if not _is_absolute(s):
            raise KGAdminError(f"Entity #{idx}: '{ent['iri']}' is not an absolute IRI (and no prefix matched).")
        if ent.get("label") not in (None, ""):
            triples.append((s, RDFS_LABEL, _literal_text(ent["label"]), 1))
        types = ent.get("type") or ent.get("types") or []
        for t in [types] if isinstance(types, str) else types:
            triples.append((s, RDF_TYPE, _expand(str(t), prefixes), 0))
        props = ent.get("properties") or {}
        if not isinstance(props, dict):
            raise KGAdminError(f"Entity #{idx}: 'properties' must be an object of predicate -> value(s).")
        for raw_pred, raw_vals in props.items():
            p = _expand(str(raw_pred), prefixes)
            if not _is_absolute(p):
                raise KGAdminError(f"Entity #{idx}: predicate '{raw_pred}' is not an absolute IRI.")
            for v in raw_vals if isinstance(raw_vals, list) else [raw_vals]:
                if isinstance(v, dict):
                    ref = v.get("iri") or v.get("@id")
                    if ref:
                        triples.append((s, p, _expand(str(ref), prefixes), 0))
                    elif "value" in v:
                        is_lit = 0 if v.get("literal") is False else 1
                        val = _literal_text(v["value"])
                        triples.append((s, p, val if is_lit else _expand(val, prefixes), is_lit))
                    else:
                        warnings.append(f"Entity #{idx}: skipped a value of {raw_pred} with no iri/value.")
                elif v is None:
                    continue
                else:
                    triples.append((s, p, _literal_text(v), 1))
    return triples, warnings


def _parse_rdf(content: str, rdf_format: str) -> list[Triple]:
    from rdflib import Dataset, Graph, Literal

    try:
        if rdf_format in ("nquads", "trig"):
            g: Any = Dataset(default_union=True)
        else:
            g = Graph()
        g.parse(data=content, format=rdf_format)
    except Exception as exc:  # rdflib raises many parser-specific exception types
        raise KGAdminError(f"Could not parse {rdf_format}: {exc}") from exc
    out: list[Triple] = []
    for s, p, o in g.triples((None, None, None)):
        out.append((str(s), str(p), str(o), 1 if isinstance(o, Literal) else 0))
    return out


def parse_input(
    content: str,
    fmt: str | None = None,
    filename: str | None = None,
    rebase: bool = True,
) -> ParsedInput:
    if not content or not content.strip():
        raise KGAdminError("Input is empty.")
    resolved = detect_format(content, fmt, filename)
    warnings: list[str] = []
    if resolved == "simple":
        triples, warnings = _parse_simple(content)
    else:
        triples = _parse_rdf(content, resolved)
    if not triples:
        raise KGAdminError("Input parsed but contains no triples.")
    if len(triples) > MAX_INPUT_TRIPLES:
        raise KGAdminError(f"Input has {len(triples):,} triples; the limit per request is {MAX_INPUT_TRIPLES:,}.")
    if rebase:
        rb = make_rebaser(SOURCE_IRI_BASE, PUBLIC_IRI_BASE)
        triples = [(rb(s), rb(p), o if lit else rb(o), lit) for s, p, o, lit in triples]
    return ParsedInput(format=resolved, triples=triples, warnings=warnings)


# --------------------------------------------------------------------------------------------
# Entity row computation (mirrors scripts/index_kg.py so edited rows look like indexed ones)
# --------------------------------------------------------------------------------------------


@dataclass
class EntityRow:
    iri: str
    local_name: str
    label: str
    kind: str
    namespace: str
    triple_count: int
    literals: str


def compute_entity_row(iri: str, rows: Iterable[PO]) -> EntityRow:
    ns, local = split_iri(iri)
    label, prio, kind = humanize_local(local), 0, "Entity"
    lits: list[str] = []
    lit_len = 0
    count = 0
    for pred, obj, is_lit in rows:
        count += 1
        if not is_lit and pred == RDF_TYPE:
            mapped = KIND_MAP.get(obj)
            if mapped and KIND_PRIORITY[mapped] > KIND_PRIORITY[kind]:
                kind = mapped
        elif is_lit:
            text = obj.strip()
            lp = pick_label_priority(pred)
            if lp > 0 and text:
                if lp > prio or (lp == prio and prio > 0 and label_rank(local, text) > label_rank(local, label)):
                    label, prio = text, lp
            if pred == PASSAGE_TEXT:
                lits.append(text[:PASSAGE_TEXT_LIMIT])
            elif lit_len < 400 and text:
                snippet = text[:120]
                lits.append(snippet)
                lit_len += len(snippet) + 1
    return EntityRow(iri, local, label, kind, ns, count, " ".join(lits))


# --------------------------------------------------------------------------------------------
# Manager
# --------------------------------------------------------------------------------------------


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _chunks(items: list[str], size: int = _SQL_CHUNK) -> Iterable[list[str]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _triple_json(s: str, p: str, o: str, lit: int) -> dict[str, Any]:
    return {"subject": s, "predicate": p, "object": o, "is_literal": bool(lit)}


@dataclass
class Plan:
    """What a request would change: per subject, triples to add and to remove."""

    mode: str
    adds: dict[str, list[PO]]
    removes: dict[str, list[PO]]
    existing: dict[str, list[PO]]
    not_found: list[Triple] = field(default_factory=list)
    # When set, removing triple T deletes only its copies with this source_file, and added
    # triples are tagged with `add_source` instead of the changeset tag.
    remove_sources: dict[Triple, str] = field(default_factory=dict)
    add_source: str | None = None

    @property
    def touched(self) -> list[str]:
        return sorted(set(self.adds) | set(self.removes))

    @property
    def n_add(self) -> int:
        return sum(len(v) for v in self.adds.values())

    @property
    def n_remove(self) -> int:
        return sum(len(v) for v in self.removes.values())


class KGAdmin:
    def __init__(
        self,
        db_path: Path,
        admin_db_path: Path,
        embeddings_path: Path,
        embed_model: str = "",
        on_embeddings_changed: Callable[[], None] | None = None,
    ) -> None:
        self.db_path = db_path
        self.admin_db_path = admin_db_path
        self.embeddings_path = embeddings_path
        self.embed_model = embed_model
        self._on_embeddings_changed = on_embeddings_changed
        self._write_lock = threading.RLock()
        self._emb_lock = threading.RLock()
        self._fts_aligned: tuple[str, bool] | None = None
        self.jobs: dict[str, dict[str, Any]] = {}

    # ---------------- connections ----------------

    @property
    def available(self) -> bool:
        return self.db_path.exists()

    def _require_db(self) -> None:
        if not self.available:
            raise KGAdminError(f"KG index not found at {self.db_path}. Run scripts/index_kg.py first.")

    def _read_conn(self) -> sqlite3.Connection:
        self._require_db()
        conn = sqlite3.connect(
            f"file:{self.db_path.resolve()}?mode=ro", uri=True, timeout=30, check_same_thread=False
        )
        conn.row_factory = sqlite3.Row
        return conn

    def _write_conn(self) -> sqlite3.Connection:
        self._require_db()
        conn = sqlite3.connect(str(self.db_path), timeout=30, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        self.admin_db_path.parent.mkdir(parents=True, exist_ok=True)
        conn.execute("ATTACH DATABASE ? AS adm", (str(self.admin_db_path),))
        # WAL so History/list reads never fail with "database is locked" during a long apply.
        conn.execute("PRAGMA adm.journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS adm.kg_changesets (
                id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                mode TEXT NOT NULL,
                source TEXT NOT NULL,
                author TEXT NOT NULL DEFAULT '',
                message TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'applied',
                triples_added INTEGER NOT NULL DEFAULT 0,
                triples_removed INTEGER NOT NULL DEFAULT 0,
                entities_touched INTEGER NOT NULL DEFAULT 0,
                summary TEXT NOT NULL DEFAULT '{}',
                reverts TEXT,
                reverted_by TEXT
            );
            CREATE TABLE IF NOT EXISTS adm.kg_change_ops (
                changeset_id TEXT NOT NULL,
                seq INTEGER NOT NULL,
                op TEXT NOT NULL,
                subject TEXT NOT NULL,
                predicate TEXT NOT NULL,
                object TEXT NOT NULL,
                is_literal INTEGER NOT NULL,
                source_file TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS adm.idx_kg_change_ops_cs ON kg_change_ops (changeset_id, seq);
            CREATE INDEX IF NOT EXISTS adm.idx_kg_change_ops_subject ON kg_change_ops (subject);
            """
        )
        return conn

    def _admin_read_conn(self) -> sqlite3.Connection | None:
        if not self.admin_db_path.exists():
            return None
        conn = sqlite3.connect(
            f"file:{self.admin_db_path.resolve()}?mode=ro", uri=True, timeout=30, check_same_thread=False
        )
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _has_table(conn: sqlite3.Connection, name: str, schema: str = "main") -> bool:
        return (
            conn.execute(
                f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name=? LIMIT 1", (name,)
            ).fetchone()
            is not None
        )

    def _check_fts_alignment(self, conn: sqlite3.Connection) -> bool:
        """index_kg.py writes entities and entities_fts in the same order, so their rowids match.
        When they do, an entity's FTS row can be found by rowid instead of a full-table scan."""
        # Cached per index build: a full re-index replaces the DB and changes `indexed_at`.
        built = conn.execute("SELECT value FROM stats WHERE key = 'indexed_at'").fetchone()
        build_key = f"{self.db_path}:{built[0] if built else ''}"
        if self._fts_aligned is None or self._fts_aligned[0] != build_key:
            row = conn.execute(
                "SELECT (SELECT COUNT(*) FROM entities) AS e, (SELECT COUNT(*) FROM entities_fts) AS f, "
                "(SELECT COUNT(*) FROM entities e JOIN entities_fts f ON f.rowid = e.rowid WHERE f.iri = e.iri) AS m"
            ).fetchone()
            self._fts_aligned = (build_key, row["e"] == row["f"] == row["m"])
        return self._fts_aligned[1]

    # ---------------- reads ----------------

    def _existing_triples(self, conn: sqlite3.Connection, subjects: list[str]) -> dict[str, list[PO]]:
        out: dict[str, list[PO]] = {s: [] for s in subjects}
        for chunk in _chunks(subjects):
            ph = ",".join("?" for _ in chunk)
            for r in conn.execute(
                f"SELECT subject, predicate, object, is_literal FROM triples WHERE subject IN ({ph}) ORDER BY rowid",
                chunk,
            ):
                out[r["subject"]].append((r["predicate"], r["object"], int(r["is_literal"])))
        return out

    def _entity_rows(self, conn: sqlite3.Connection, iris: list[str]) -> dict[str, sqlite3.Row]:
        out: dict[str, sqlite3.Row] = {}
        for chunk in _chunks(iris):
            ph = ",".join("?" for _ in chunk)
            for r in conn.execute(f"SELECT rowid AS rid, * FROM entities WHERE iri IN ({ph})", chunk):
                out[r["iri"]] = r
        return out

    def get_entity_raw(self, iri: str, limit: int = 1000) -> dict[str, Any] | None:
        conn = self._read_conn()
        try:
            ent = conn.execute("SELECT * FROM entities WHERE iri = ?", (iri,)).fetchone()
            out_rows = conn.execute(
                "SELECT predicate, object, is_literal, source_file FROM triples WHERE subject = ? ORDER BY rowid LIMIT ?",
                (iri, limit),
            ).fetchall()
            if ent is None and not out_rows:
                return None
            incoming = conn.execute("SELECT COUNT(*) FROM triples WHERE object = ? AND is_literal = 0", (iri,)).fetchone()[0]
            history = self._history_for(iri, limit=20)
            return {
                "iri": iri,
                "entity": dict(ent) if ent else None,
                "kg": kg_partition_of(iri, ent["source_file"] if ent else ""),
                "triples": [
                    {
                        "predicate": r["predicate"],
                        "object": r["object"],
                        "is_literal": bool(r["is_literal"]),
                        "source_file": r["source_file"],
                    }
                    for r in out_rows
                ],
                "incoming_count": int(incoming),
                "history": history,
            }
        finally:
            conn.close()

    def list_sources(self) -> list[dict[str, Any]]:
        conn = self._read_conn()
        try:
            return [
                {"source_file": r[0], "triples": int(r[1]), "admin": r[0].startswith("admin/")}
                for r in conn.execute(
                    "SELECT source_file, COUNT(*) FROM triples GROUP BY source_file ORDER BY source_file"
                )
            ]
        finally:
            conn.close()

    def _history_for(self, iri: str, limit: int = 20) -> list[dict[str, Any]]:
        conn = self._admin_read_conn()
        if conn is None:
            return []
        try:
            if not self._has_table(conn, "kg_changesets"):
                return []
            rows = conn.execute(
                """
                SELECT c.id, c.created_at, c.mode, c.source, c.author, c.message, c.status,
                       SUM(o.op = 'add') AS added, SUM(o.op = 'remove') AS removed
                FROM kg_change_ops o JOIN kg_changesets c ON c.id = o.changeset_id
                WHERE o.subject = ?
                GROUP BY c.id ORDER BY c.created_at DESC LIMIT ?
                """,
                (iri, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def export_entity(self, iri: str, fmt: str = "turtle") -> str:
        from rdflib import BNode, Graph, Literal, URIRef

        rdf_fmt = FORMAT_ALIASES.get(fmt.lower(), "")
        if rdf_fmt in ("", "simple", "nquads", "trig"):
            raise KGAdminError("Export format must be turtle, nt, json-ld, n3 or xml.")
        raw = self.get_entity_raw(iri, limit=100_000)
        if raw is None:
            raise KeyError(iri)

        def node(term: str) -> Any:
            return URIRef(term) if _is_absolute(term) and not term.startswith("_:") else BNode(term.removeprefix("_:"))

        g = Graph()
        for prefix, ns in COMMON_PREFIXES.items():
            g.bind(prefix, ns)
        s = node(iri)
        for t in raw["triples"]:
            g.add((s, URIRef(t["predicate"]), Literal(t["object"]) if t["is_literal"] else node(t["object"])))
        return g.serialize(format=rdf_fmt)

    # ---------------- validation ----------------

    def validate(self, parsed: ParsedInput) -> dict[str, Any]:
        issues: list[dict[str, Any]] = [{"level": "warning", "message": w} for w in parsed.warnings]
        by_subject = parsed.by_subject()
        subjects = list(by_subject)
        predicates = sorted({p for _, p, _, _ in parsed.triples})
        iri_objects = sorted({o for _, _, o, lit in parsed.triples if not lit and o not in by_subject})

        def issue(level: str, message: str, iri: str | None = None) -> None:
            issues.append({"level": level, "message": message, **({"iri": iri} if iri else {})})

        for s in subjects:
            if s.startswith("_:") or "://" not in s:
                issue("warning", "Blank-node or non-HTTP subject: it gets a new identity on every load, so diffs and updates cannot match it.", s)
            elif not s.startswith(PUBLIC_IRI_BASE):
                issue("info", f"Subject is outside {PUBLIC_IRI_BASE}.", s)

        conn = self._read_conn()
        try:
            existing_entities = self._entity_rows(conn, subjects)
            for s, rows in by_subject.items():
                if s in existing_entities:
                    continue
                if not any(p == RDF_TYPE for p, _, _ in rows):
                    issue("warning", "New entity has no rdf:type, so it will be indexed with kind 'Entity'.", s)
                if not any(lit and pick_label_priority(p) > 0 for p, _, lit in rows):
                    issue("info", "New entity has no label-like literal (rdfs:label, skos:prefLabel, *name, *title); its label is derived from the IRI.", s)

            unknown_preds = []
            for p in predicates[:200]:
                if conn.execute("SELECT 1 FROM triples WHERE predicate = ? LIMIT 1", (p,)).fetchone() is None:
                    unknown_preds.append(p)
            for p in unknown_preds:
                issue("info", "Predicate is not used anywhere in the current KG.", p)

            known_objs = set(self._entity_rows(conn, iri_objects[:5000]))
            dangling = [o for o in iri_objects[:5000] if o not in known_objs and "://" in o and not o.startswith(tuple(COMMON_PREFIXES.values()))]
            for o in dangling[:100]:
                issue("info", "IRI object is not an entity in the KG (dangling link).", o)
            if len(dangling) > 100:
                issue("info", f"... and {len(dangling) - 100} more dangling IRI objects.")
        finally:
            conn.close()

        return {
            "valid": not any(i["level"] == "error" for i in issues),
            "format": parsed.format,
            "triples": len(parsed.triples),
            "subjects": len(subjects),
            "new_subjects": len([s for s in subjects if s not in existing_entities]),
            "existing_subjects": len([s for s in subjects if s in existing_entities]),
            "predicates": len(predicates),
            "issues": issues,
        }

    # ---------------- diff ----------------

    def plan(self, parsed: ParsedInput, mode: str, source_file: str | None = None) -> Plan:
        if mode not in MODES:
            raise KGAdminError(f"Unknown mode '{mode}'. Use one of: {', '.join(MODES)}")
        by_subject = parsed.by_subject()
        if mode == "sync":
            if not source_file or not source_file.strip():
                raise KGAdminError("Mode 'sync' needs source_file, e.g. 'dimensions/geography/tbox.ttl'.")
            return self._plan_sync(by_subject, source_file.strip())
        conn = self._read_conn()
        try:
            existing = self._existing_triples(conn, list(by_subject))
        finally:
            conn.close()
        plan = self._plan_from(mode, by_subject, existing)
        if source_file and source_file.strip():
            # Tag added triples with their real file (e.g. when a large file is ingested in parts),
            # so provenance, partitioning and a later sync of that file all see them correctly.
            plan.add_source = source_file.strip()
        return plan

    def _plan_sync(self, by_subject: dict[str, list[PO]], source_file: str) -> Plan:
        conn = self._read_conn()
        try:
            from_src: dict[str, list[PO]] = defaultdict(list)
            for r in conn.execute(
                "SELECT subject, predicate, object, is_literal FROM triples WHERE source_file = ? ORDER BY rowid",
                (source_file,),
            ):
                from_src[r["subject"]].append((r["predicate"], r["object"], int(r["is_literal"])))
            subjects = list(dict.fromkeys([*by_subject, *from_src]))
            existing = self._existing_triples(conn, subjects)
        finally:
            conn.close()
        adds: dict[str, list[PO]] = {}
        removes: dict[str, list[PO]] = {}
        remove_sources: dict[Triple, str] = {}
        for s in subjects:
            want = set(by_subject.get(s, []))
            have = set(existing.get(s, []))
            add = [t for t in dict.fromkeys(by_subject.get(s, [])) if t not in have]
            rm = [t for t in dict.fromkeys(from_src.get(s, [])) if t not in want]
            if add:
                adds[s] = add
            if rm:
                removes[s] = rm
                remove_sources.update({(s, *t): source_file for t in rm})
        return Plan(
            mode="sync",
            adds=adds,
            removes=removes,
            existing=existing,
            remove_sources=remove_sources,
            add_source=source_file,
        )

    @staticmethod
    def _plan_from(mode: str, by_subject: dict[str, list[PO]], existing: dict[str, list[PO]]) -> Plan:
        adds: dict[str, list[PO]] = {}
        removes: dict[str, list[PO]] = {}
        not_found: list[Triple] = []
        for s, wanted in by_subject.items():
            have = existing.get(s, [])
            have_set = set(have)
            want_set = set(wanted)
            if mode == "delete":
                rm = [t for t in dict.fromkeys(have) if t in want_set]
                not_found.extend((s, *t) for t in wanted if t not in have_set)
                add: list[PO] = []
            else:
                add = [t for t in wanted if t not in have_set]
                if mode == "merge":
                    rm = []
                elif mode == "patch":
                    preds = {p for p, _, _ in wanted}
                    rm = [t for t in dict.fromkeys(have) if t[0] in preds and t not in want_set]
                else:  # replace
                    rm = [t for t in dict.fromkeys(have) if t not in want_set]
            if add:
                adds[s] = add
            if rm:
                removes[s] = rm
        return Plan(mode=mode, adds=adds, removes=removes, existing=existing, not_found=not_found)

    def describe_plan(self, plan: Plan, subjects: Iterable[str] | None = None) -> dict[str, Any]:
        subjects = list(subjects) if subjects is not None else list(plan.existing)
        conn = self._read_conn()
        try:
            before_rows = self._entity_rows(conn, subjects)
        finally:
            conn.close()

        counts = {"new": 0, "modified": 0, "unchanged": 0, "removed": 0}
        details: list[dict[str, Any]] = []
        order = {"new": 0, "removed": 1, "modified": 2, "unchanged": 3}
        for s in subjects:
            have = plan.existing.get(s, [])
            add = plan.adds.get(s, [])
            rm = plan.removes.get(s, [])
            rm_set = set(rm)
            if plan.remove_sources:
                # A source-scoped removal keeps the triple when another file also asserts it.
                rm_set = {t for t in rm if (s, *t) not in plan.remove_sources or have.count(t) <= 1}
            after = [t for t in have if t not in rm_set] + add
            if not have and add:
                status = "new"
            elif have and not after:
                status = "removed"
            elif add or rm:
                status = "modified"
            else:
                status = "unchanged"
            counts[status] += 1
            before = before_rows.get(s)
            after_row = compute_entity_row(s, after) if after else None
            detail: dict[str, Any] = {
                "iri": s,
                "status": status,
                "kg": kg_partition_of(s, before["source_file"] if before else ""),
                "label_before": before["label"] if before else None,
                "label_after": after_row.label if after_row else None,
                "kind_before": before["kind"] if before else None,
                "kind_after": after_row.kind if after_row else None,
                "triples_before": len(have),
                "triples_after": len(after),
                "added_count": len(add),
                "removed_count": len(rm),
                "added": [{"predicate": p, "object": o, "is_literal": bool(l)} for p, o, l in add[:MAX_DETAIL_TRIPLES]],
                "removed": [{"predicate": p, "object": o, "is_literal": bool(l)} for p, o, l in rm[:MAX_DETAIL_TRIPLES]],
            }
            if len(add) > MAX_DETAIL_TRIPLES or len(rm) > MAX_DETAIL_TRIPLES:
                detail["truncated"] = True
            details.append(detail)
        details.sort(key=lambda d: (order[d["status"]], d["iri"]))

        return {
            "mode": plan.mode,
            "mode_help": MODE_HELP.get(plan.mode, ""),
            "summary": {
                "subjects": len(subjects),
                "new_entities": counts["new"],
                "modified_entities": counts["modified"],
                "unchanged_entities": counts["unchanged"],
                "removed_entities": counts["removed"],
                "triples_added": plan.n_add,
                "triples_removed": plan.n_remove,
                "not_found": len(plan.not_found),
                "has_changes": bool(plan.n_add or plan.n_remove),
                # Blank nodes get fresh IDs on every parse, so their triples always show as
                # removed + re-added even when the structure is identical.
                "blank_node_triples_added": sum(
                    1 for s, rows in plan.adds.items() for _, o, lit in rows if _is_bnode(s) or (not lit and _is_bnode(o))
                ),
                "blank_node_triples_removed": sum(
                    1 for s, rows in plan.removes.items() for _, o, lit in rows if _is_bnode(s) or (not lit and _is_bnode(o))
                ),
            },
            "entities": details[:MAX_DETAIL_ENTITIES],
            "entities_truncated": len(details) > MAX_DETAIL_ENTITIES,
            "not_found": [_triple_json(*t) for t in plan.not_found[:MAX_DETAIL_TRIPLES]],
        }

    def diff(self, parsed: ParsedInput, mode: str, source_file: str | None = None) -> dict[str, Any]:
        plan = self.plan(parsed, mode, source_file)
        return self.describe_plan(plan, list(plan.existing) if mode == "sync" else list(parsed.by_subject()))

    @staticmethod
    def compare(old: ParsedInput, new: ParsedInput) -> dict[str, Any]:
        """Diff two KG inputs against each other (no database involved)."""
        old_s, new_s = old.by_subject(), new.by_subject()
        subjects = sorted(set(old_s) | set(new_s))
        counts = {"added": 0, "removed": 0, "modified": 0, "unchanged": 0}
        details = []
        t_add = t_rm = 0
        for s in subjects:
            a, b = set(old_s.get(s, [])), set(new_s.get(s, []))
            plus, minus = sorted(b - a), sorted(a - b)
            t_add += len(plus)
            t_rm += len(minus)
            status = "added" if not a else "removed" if not b else "modified" if (plus or minus) else "unchanged"
            counts[status] += 1
            if status != "unchanged" and len(details) < MAX_DETAIL_ENTITIES:
                details.append(
                    {
                        "iri": s,
                        "status": status,
                        "added": [{"predicate": p, "object": o, "is_literal": bool(l)} for p, o, l in plus[:MAX_DETAIL_TRIPLES]],
                        "removed": [{"predicate": p, "object": o, "is_literal": bool(l)} for p, o, l in minus[:MAX_DETAIL_TRIPLES]],
                    }
                )
        return {
            "summary": {
                "subjects": len(subjects),
                "added_entities": counts["added"],
                "removed_entities": counts["removed"],
                "modified_entities": counts["modified"],
                "unchanged_entities": counts["unchanged"],
                "triples_added": t_add,
                "triples_removed": t_rm,
            },
            "entities": details,
            "entities_truncated": counts["added"] + counts["removed"] + counts["modified"] > len(details),
        }

    # ---------------- writes ----------------

    def apply(
        self,
        parsed: ParsedInput,
        mode: str,
        source: str = "",
        author: str = "",
        message: str = "",
        source_file: str | None = None,
    ) -> dict[str, Any]:
        with self._write_lock:
            plan = self.plan(parsed, mode, source_file)
            diff = self.describe_plan(plan, list(plan.existing) if mode == "sync" else list(parsed.by_subject()))
            if not diff["summary"]["has_changes"]:
                return {"applied": False, "reason": "No changes: the KG already matches the input.", "diff": diff}
            if mode == "sync" and not source:
                source = f"sync:{plan.add_source}"
            changeset = self._commit(plan, mode=mode, source=source, author=author, message=message, summary=diff["summary"])
            return {"applied": True, "changeset": changeset, "diff": diff}

    def delete_entity(self, iri: str, cascade: bool = False, author: str = "", message: str = "") -> dict[str, Any]:
        """Remove every outgoing triple of `iri` (and, with cascade, every triple pointing at it)."""
        with self._write_lock:
            conn = self._read_conn()
            try:
                subjects = [iri]
                if cascade:
                    subjects += [
                        r[0]
                        for r in conn.execute(
                            "SELECT DISTINCT subject FROM triples WHERE object = ? AND is_literal = 0 AND subject != ?",
                            (iri, iri),
                        )
                    ]
                existing = self._existing_triples(conn, subjects)
            finally:
                conn.close()
            if not existing[iri]:
                raise KeyError(iri)
            removes: dict[str, list[PO]] = {iri: list(dict.fromkeys(existing[iri]))}
            for s in subjects[1:]:
                rm = [t for t in dict.fromkeys(existing[s]) if t[1] == iri and not t[2]]
                if rm:
                    removes[s] = rm
            plan = Plan(mode="delete", adds={}, removes=removes, existing=existing)
            diff = self.describe_plan(plan, subjects)
            changeset = self._commit(
                plan, mode="delete-entity", source=f"delete:{iri}", author=author, message=message, summary=diff["summary"]
            )
            return {"applied": True, "changeset": changeset, "diff": diff}

    def _commit(
        self,
        plan: Plan,
        mode: str,
        source: str,
        author: str,
        message: str,
        summary: dict[str, Any],
        reverts: str | None = None,
        source_files: dict[Triple, str] | None = None,
    ) -> dict[str, Any]:
        cs_id = uuid.uuid4().hex[:12]
        tag = f"admin/{source.strip() or cs_id}"[:200]
        created = _now()
        conn = self._write_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            ops: list[tuple] = []
            seq = 0
            for s, rows in plan.removes.items():
                for p, o, lit in rows:
                    removed_from = self._delete_triple(conn, (s, p, o, lit), plan.remove_sources.get((s, p, o, lit)))
                    if removed_from is None:
                        continue
                    seq += 1
                    ops.append((cs_id, seq, "remove", s, p, o, lit, removed_from))
            insert_rows = []
            for s, rows in plan.adds.items():
                for p, o, lit in rows:
                    sf = (source_files or {}).get((s, p, o, lit), plan.add_source or tag)
                    insert_rows.append((s, p, o, lit, sf))
                    seq += 1
                    ops.append((cs_id, seq, "add", s, p, o, lit, sf))
            conn.executemany(
                "INSERT INTO triples (subject, predicate, object, is_literal, source_file) VALUES (?, ?, ?, ?, ?)",
                insert_rows,
            )
            n_add = sum(1 for op in ops if op[2] == "add")
            n_rm = len(ops) - n_add
            entity_delta = self._refresh_entities(conn, plan.touched, plan.add_source or tag)
            self._bump_stats(conn, n_add - n_rm, entity_delta)
            if any(not op[7].startswith("admin/") for op in ops):
                self._recount_files(conn)
            conn.execute(
                """
                INSERT INTO adm.kg_changesets
                    (id, created_at, mode, source, author, message, status, triples_added, triples_removed,
                     entities_touched, summary, reverts)
                VALUES (?, ?, ?, ?, ?, ?, 'applied', ?, ?, ?, ?, ?)
                """,
                (cs_id, created, mode, tag, author, message, n_add, n_rm, len(plan.touched), json.dumps(summary), reverts),
            )
            conn.executemany("INSERT INTO adm.kg_change_ops VALUES (?, ?, ?, ?, ?, ?, ?, ?)", ops)
            if reverts:
                conn.execute(
                    "UPDATE adm.kg_changesets SET status='reverted', reverted_by=? WHERE id=?", (cs_id, reverts)
                )
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        return {
            "id": cs_id,
            "created_at": created,
            "mode": mode,
            "source": tag,
            "author": author,
            "message": message,
            "triples_added": n_add,
            "triples_removed": n_rm,
            "entities_touched": plan.touched,
            "entities_deleted": list(entity_delta["deleted"]),
            "reverts": reverts,
        }

    @staticmethod
    def _delete_triple(conn: sqlite3.Connection, t: Triple, only_source: str | None) -> str | None:
        """Delete a triple (every copy, or only the copies from `only_source`).
        Returns the source_file it was removed from, or None when nothing matched."""
        where = "subject=? AND predicate=? AND object=? AND is_literal=?"
        params: tuple = t
        if only_source is not None:
            where += " AND source_file=?"
            params = (*t, only_source)
        r = conn.execute(f"SELECT source_file FROM triples WHERE {where} LIMIT 1", params).fetchone()
        if r is None:
            return None
        conn.execute(f"DELETE FROM triples WHERE {where}", params)
        return r["source_file"]

    def _refresh_entities(self, conn: sqlite3.Connection, iris: list[str], default_source: str) -> dict[str, Any]:
        """Recompute entities + entities_fts rows for `iris` from their current triples."""
        aligned = self._check_fts_alignment(conn)
        existing_rows = self._entity_rows(conn, iris)
        current = self._existing_triples(conn, iris)
        kinds: defaultdict[str, int] = defaultdict(int)
        delta = {"created": 0, "deleted": {}, "kinds": kinds}

        def fts_delete(rid: int, iri: str) -> None:
            if aligned:
                conn.execute("DELETE FROM entities_fts WHERE rowid = ?", (rid,))
            else:
                conn.execute("DELETE FROM entities_fts WHERE iri = ?", (iri,))

        for iri in iris:
            rows = current.get(iri, [])
            old = existing_rows.get(iri)
            if not rows:
                if old is not None:
                    fts_delete(old["rid"], iri)
                    conn.execute("DELETE FROM entities WHERE rowid = ?", (old["rid"],))
                    kinds[old["kind"]] -= 1
                    delta["deleted"][iri] = old["kind"]
                continue
            e = compute_entity_row(iri, rows)
            fts_vals = (e.iri, e.local_name, e.label, e.literals, e.kind, e.namespace)
            if old is not None:
                conn.execute(
                    "UPDATE entities SET local_name=?, label=?, kind=?, namespace=?, triple_count=? WHERE rowid=?",
                    (e.local_name, e.label, e.kind, e.namespace, e.triple_count, old["rid"]),
                )
                fts_delete(old["rid"], iri)
                rid = old["rid"]
                if old["kind"] != e.kind:
                    kinds[old["kind"]] -= 1
                    kinds[e.kind] += 1
            else:
                cur = conn.execute(
                    "INSERT INTO entities (iri, local_name, label, kind, namespace, source_file, triple_count) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (e.iri, e.local_name, e.label, e.kind, e.namespace, default_source, e.triple_count),
                )
                rid = cur.lastrowid
                kinds[e.kind] += 1
                delta["created"] += 1
            if aligned:
                conn.execute(
                    "INSERT INTO entities_fts (rowid, iri, local_name, label, literals, kind, namespace) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (rid, *fts_vals),
                )
            else:
                conn.execute(
                    "INSERT INTO entities_fts (iri, local_name, label, literals, kind, namespace) VALUES (?, ?, ?, ?, ?, ?)",
                    fts_vals,
                )
        return delta

    @staticmethod
    def _bump_stats(conn: sqlite3.Connection, triple_delta: int, entity_delta: dict[str, Any]) -> None:
        ent_change = entity_delta["created"] - len(entity_delta["deleted"])
        updates = {"total_triples": triple_delta, "total_entities": ent_change}
        updates.update({f"kind_{k}": v for k, v in entity_delta["kinds"].items() if v})
        for key, d in updates.items():
            if not d:
                continue
            conn.execute(
                "INSERT INTO stats (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = CAST(CAST(value AS INTEGER) + ? AS TEXT)",
                (key, str(max(d, 0)), d),
            )
        conn.execute(
            "INSERT INTO stats (key, value) VALUES ('admin_updated_at', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (_now(),),
        )

    @staticmethod
    def _recount_files(conn: sqlite3.Connection) -> None:
        """Keep `files_indexed` true to the triples; hand-made admin edits are not files."""
        conn.execute(
            "INSERT INTO stats (key, value) "
            "SELECT 'files_indexed', CAST(COUNT(DISTINCT source_file) AS TEXT) FROM triples "
            "WHERE source_file NOT LIKE 'admin/%' "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
        )

    # ---------------- changesets ----------------

    def list_changesets(self, limit: int = 50, offset: int = 0, subject: str | None = None) -> dict[str, Any]:
        conn = self._admin_read_conn()
        if conn is None or not self._has_table(conn, "kg_changesets"):
            return {"total": 0, "changesets": []}
        try:
            if subject:
                where = "WHERE id IN (SELECT changeset_id FROM kg_change_ops WHERE subject = ?)"
                params: tuple = (subject,)
            else:
                where, params = "", ()
            total = conn.execute(f"SELECT COUNT(*) FROM kg_changesets {where}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT * FROM kg_changesets {where} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["summary"] = json.loads(d["summary"] or "{}")
                out.append(d)
            return {"total": int(total), "changesets": out}
        finally:
            conn.close()

    def get_changeset(self, cs_id: str, limit_ops: int = 2000) -> dict[str, Any] | None:
        conn = self._admin_read_conn()
        if conn is None or not self._has_table(conn, "kg_changesets"):
            return None
        try:
            row = conn.execute("SELECT * FROM kg_changesets WHERE id = ?", (cs_id,)).fetchone()
            if row is None:
                return None
            ops = conn.execute(
                "SELECT op, subject, predicate, object, is_literal, source_file FROM kg_change_ops "
                "WHERE changeset_id = ? ORDER BY seq LIMIT ?",
                (cs_id, limit_ops),
            ).fetchall()
            d = dict(row)
            d["summary"] = json.loads(d["summary"] or "{}")
            d["ops"] = [{**dict(o), "is_literal": bool(o["is_literal"])} for o in ops]
            d["ops_truncated"] = d["triples_added"] + d["triples_removed"] > len(ops)
            return d
        finally:
            conn.close()

    def _changeset_ops(self, cs_id: str) -> list[sqlite3.Row]:
        conn = self._admin_read_conn()
        if conn is None:
            return []
        try:
            return conn.execute(
                "SELECT op, subject, predicate, object, is_literal, source_file FROM kg_change_ops "
                "WHERE changeset_id = ? ORDER BY seq",
                (cs_id,),
            ).fetchall()
        finally:
            conn.close()

    def revert(self, cs_id: str, force: bool = False, author: str = "", message: str = "") -> dict[str, Any]:
        with self._write_lock:
            cs = self.get_changeset(cs_id, limit_ops=0)
            if cs is None:
                raise KeyError(cs_id)
            if cs["status"] == "reverted":
                raise KGConflictError(f"Changeset {cs_id} was already reverted by {cs['reverted_by']}.")
            ops = self._changeset_ops(cs_id)
            subjects = sorted({o["subject"] for o in ops})
            if not force:
                later = self._later_changesets_touching(cs_id, cs["created_at"], subjects)
                if later:
                    raise KGConflictError(
                        f"Later changesets touch the same entities: {', '.join(later[:10])}. "
                        "Revert those first, or pass force=true."
                    )
            conn = self._read_conn()
            try:
                existing = self._existing_triples(conn, subjects)
            finally:
                conn.close()
            adds: dict[str, list[PO]] = defaultdict(list)
            removes: dict[str, list[PO]] = defaultdict(list)
            source_files: dict[Triple, str] = {}
            remove_sources: dict[Triple, str] = {}
            for o in reversed(ops):
                t: PO = (o["predicate"], o["object"], int(o["is_literal"]))
                have = set(existing.get(o["subject"], []))
                if o["op"] == "add" and t in have and t not in removes[o["subject"]]:
                    removes[o["subject"]].append(t)
                    # undo exactly the copy this changeset added, not the same fact from another file
                    remove_sources[(o["subject"], *t)] = o["source_file"]
                elif o["op"] == "remove" and t not in adds[o["subject"]] and (
                    t not in have or cs["mode"] == "sync"
                ):
                    adds[o["subject"]].append(t)
                    source_files[(o["subject"], *t)] = o["source_file"]
            plan = Plan(
                mode="revert",
                adds={k: v for k, v in adds.items() if v},
                removes={k: v for k, v in removes.items() if v},
                existing=existing,
                remove_sources=remove_sources,
            )
            diff = self.describe_plan(plan, subjects)
            changeset = self._commit(
                plan,
                mode="revert",
                source=f"revert:{cs_id}",
                author=author,
                message=message or f"Revert {cs_id}",
                summary=diff["summary"],
                reverts=cs_id,
                source_files=source_files,
            )
            return {"applied": True, "changeset": changeset, "diff": diff}

    def _later_changesets_touching(self, cs_id: str, created_at: str, subjects: list[str]) -> list[str]:
        conn = self._admin_read_conn()
        if conn is None:
            return []
        try:
            found: set[str] = set()
            for chunk in _chunks(subjects):
                ph = ",".join("?" for _ in chunk)
                for r in conn.execute(
                    f"""
                    SELECT DISTINCT c.id FROM kg_change_ops o JOIN kg_changesets c ON c.id = o.changeset_id
                    WHERE o.subject IN ({ph}) AND c.id != ? AND c.created_at > ? AND c.status = 'applied'
                      AND (c.reverts IS NULL OR c.reverts != ?)
                    """,
                    (*chunk, cs_id, created_at, cs_id),
                ):
                    found.add(r[0])
            return sorted(found)
        finally:
            conn.close()

    def replay_changesets(self, since: str | None = None) -> dict[str, Any]:
        """Re-apply logged changesets (oldest first) after a full re-index wiped them from the index.
        Every op is idempotent: an add is skipped when the triple exists, a remove when it does not."""
        with self._write_lock:
            listing = self.list_changesets(limit=1_000_000)["changesets"]
            ordered = sorted(listing, key=lambda c: c["created_at"])
            if since:
                ordered = [c for c in ordered if c["created_at"] > since]
            total_add = total_rm = 0
            touched_all: set[str] = set()
            for cs in ordered:
                ops = self._changeset_ops(cs["id"])
                subjects = sorted({o["subject"] for o in ops})
                conn = self._read_conn()
                try:
                    existing = self._existing_triples(conn, subjects)
                finally:
                    conn.close()
                adds: dict[str, list[PO]] = defaultdict(list)
                removes: dict[str, list[PO]] = defaultdict(list)
                state = {s: set(v) for s, v in existing.items()}
                sf_map: dict[Triple, str] = {}
                rm_src: dict[Triple, str] = {}
                scoped = cs["mode"] == "sync"
                for o in ops:
                    t: PO = (o["predicate"], o["object"], int(o["is_literal"]))
                    s = o["subject"]
                    if o["op"] == "add" and t not in state[s]:
                        state[s].add(t)
                        if t in removes[s]:
                            removes[s].remove(t)
                        else:
                            adds[s].append(t)
                            sf_map[(s, *t)] = o["source_file"]
                    elif o["op"] == "remove" and t in state[s]:
                        if not scoped:
                            state[s].discard(t)
                        if t in adds[s]:
                            adds[s].remove(t)
                        else:
                            removes[s].append(t)
                            if scoped:
                                rm_src[(s, *t)] = o["source_file"]
                plan = Plan(
                    mode="replay",
                    adds={k: v for k, v in adds.items() if v},
                    removes={k: v for k, v in removes.items() if v},
                    existing=existing,
                    remove_sources=rm_src,
                )
                if plan.n_add or plan.n_remove:
                    self._apply_raw(plan, sf_map, default_source=cs["source"])
                    total_add += plan.n_add
                    total_rm += plan.n_remove
                    touched_all.update(plan.touched)
            return {
                "changesets_replayed": len(ordered),
                "triples_added": total_add,
                "triples_removed": total_rm,
                "entities_touched": sorted(touched_all),
            }

    def _apply_raw(self, plan: Plan, source_files: dict[Triple, str], default_source: str) -> None:
        """Apply a plan to the index without logging a new changeset (used by replay)."""
        conn = self._write_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            before = conn.execute("SELECT COUNT(*) FROM triples").fetchone()[0]
            for s, rows in plan.removes.items():
                for p, o, lit in rows:
                    self._delete_triple(conn, (s, p, o, lit), plan.remove_sources.get((s, p, o, lit)))
            n_rm = before - conn.execute("SELECT COUNT(*) FROM triples").fetchone()[0]
            rows_in = [
                (s, p, o, lit, source_files.get((s, p, o, lit), default_source))
                for s, rows in plan.adds.items()
                for p, o, lit in rows
            ]
            conn.executemany(
                "INSERT INTO triples (subject, predicate, object, is_literal, source_file) VALUES (?, ?, ?, ?, ?)", rows_in
            )
            delta = self._refresh_entities(conn, plan.touched, default_source)
            self._bump_stats(conn, len(rows_in) - n_rm, delta)
            self._recount_files(conn)
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    # ---------------- embeddings + web linking ----------------

    def embedding_texts(self, iris: list[str]) -> list[tuple[str, str]]:
        """Same text recipe as scripts/embed_kg.py, for the given entities that should be embedded."""
        conn = self._read_conn()
        try:
            rows = self._entity_rows(conn, iris)
            eligible = [
                i for i in iris
                if i in rows and rows[i]["kind"] != "Observation" and i.startswith("http")
                # Passages live in the passage vector store: scripts/embed_passages.py.
                and not fnmatchcase(rows[i]["source_file"], PASSAGE_SOURCE_GLOB)
            ]
            triples = self._existing_triples(conn, eligible)
        finally:
            conn.close()
        out = []
        for iri in eligible:
            r = rows[iri]
            snips: list[str] = []
            for p, o, lit in triples[iri]:
                if len(snips) >= 6:
                    break
                pred = split_iri(p)[1]
                if lit:
                    snips.append(f"{pred}: {o[:90]}")
                elif p != RDF_TYPE:
                    snips.append(f"{pred}: {split_iri(o)[1]}")
            text = f"{r['label']} ({r['kind']}) — {r['local_name']}"
            if snips:
                text += ". " + "; ".join(snips)
            out.append((iri, text))
        return out

    def _load_embeddings(self) -> tuple[list[str], np.ndarray | None, str | None]:
        if not self.embeddings_path.exists():
            return [], None, None
        data = np.load(str(self.embeddings_path), allow_pickle=True)
        iris = [str(x) for x in data["iris"].tolist()]
        vecs = data["vectors"].astype(np.float32)
        model = str(data["model"][0]) if "model" in data else None
        return iris, vecs, model

    def _save_embeddings(self, iris: list[str], vecs: np.ndarray, model: str) -> None:
        self.embeddings_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.embeddings_path.with_name(self.embeddings_path.name + ".tmp.npz")
        np.savez_compressed(
            tmp,
            iris=np.asarray(iris, dtype=object),
            vectors=vecs.astype(np.float16),
            model=np.asarray([model]),
            dim=np.asarray([vecs.shape[1] if vecs.size else 0], dtype=np.int32),
        )
        tmp.replace(self.embeddings_path)

    def embeddings_info(self) -> dict[str, Any]:
        iris, vecs, model = self._load_embeddings()
        return {
            "path": str(self.embeddings_path),
            "exists": self.embeddings_path.exists(),
            "count": len(iris),
            "dim": int(vecs.shape[1]) if vecs is not None and vecs.size else 0,
            "model": model,
        }

    def missing_embeddings(self, limit: int = 500) -> list[str]:
        """Embeddable entities that have no vector yet; admin-added first.

        Same scope as scripts/embed_kg.py: no observations, no blank nodes, and none of the
        ~70k fine-grained ADM4/ADM5 geography members."""
        iris, _, _ = self._load_embeddings()
        have = set(iris)
        conn = self._read_conn()
        try:
            out: list[str] = []
            for r in conn.execute(
                "SELECT iri FROM entities WHERE kind != 'Observation' AND iri LIKE 'http%' "
                "AND source_file NOT IN (?, ?) AND source_file NOT GLOB ? "
                "ORDER BY (source_file LIKE 'admin/%') DESC, rowid DESC",
                (*EMBED_EXCLUDED_SOURCES, PASSAGE_SOURCE_GLOB),
            ):
                if r[0] not in have:
                    out.append(r[0])
                    if len(out) >= limit:
                        break
            return out
        finally:
            conn.close()

    async def embed_and_link(
        self,
        iris: list[str],
        embed_fn: Callable[[list[str]], Awaitable[list[list[float]]]],
        deleted: list[str] | None = None,
        link: bool = True,
        top_k: int = 5,
        min_cosine: float = 0.6,
    ) -> dict[str, Any]:
        """Embed `iris`, write their vectors into the embeddings file (dropping `deleted`), then link
        each one to its nearest neighbours in *other* KG partitions inside `cross_kg_links`."""
        import asyncio

        t0 = time.perf_counter()
        deleted = deleted or []
        items = await asyncio.to_thread(self.embedding_texts, iris)
        vectors: list[list[float]] = []
        for start in range(0, len(items), EMBED_BATCH):
            batch = [t for _, t in items[start : start + EMBED_BATCH]]
            vectors.extend(await embed_fn(batch))
        if len(vectors) != len(items):
            raise RuntimeError(f"Embedding returned {len(vectors)} vectors for {len(items)} inputs.")
        new_iris = [i for i, _ in items]
        result = await asyncio.to_thread(
            self._store_vectors_and_link, new_iris, vectors, iris, deleted, link, top_k, min_cosine
        )
        result["skipped_not_embeddable"] = sorted(set(iris) - set(new_iris) - set(deleted))
        result["elapsed_seconds"] = round(time.perf_counter() - t0, 2)
        return result

    def _store_vectors_and_link(
        self,
        new_iris: list[str],
        vectors: list[list[float]],
        touched: list[str],
        deleted: list[str],
        link: bool,
        top_k: int,
        min_cosine: float,
    ) -> dict[str, Any]:
        with self._emb_lock:
            iris, vecs, model = self._load_embeddings()
            model = model or self.embed_model or "unknown"
            new = np.asarray(vectors, dtype=np.float32).reshape(len(vectors), -1) if vectors else None
            if new is not None and new.size:
                norms = np.linalg.norm(new, axis=1, keepdims=True)
                norms[norms == 0] = 1.0
                new = new / norms
                if vecs is not None and vecs.size and vecs.shape[1] != new.shape[1]:
                    raise RuntimeError(
                        f"Embedding dimension {new.shape[1]} does not match the stored {vecs.shape[1]} ({model}). "
                        "Re-run scripts/embed_kg.py with the current model."
                    )
            drop = set(touched) | set(deleted)
            keep = [i for i, iri in enumerate(iris) if iri not in drop]
            kept_iris = [iris[i] for i in keep]
            kept_vecs = vecs[keep] if vecs is not None and vecs.size else None
            if new is not None and new.size:
                all_iris = kept_iris + new_iris
                all_vecs = new if kept_vecs is None or not kept_vecs.size else np.vstack([kept_vecs, new])
            else:
                all_iris = kept_iris
                all_vecs = kept_vecs if kept_vecs is not None else np.zeros((0, 0), dtype=np.float32)
            if all_iris or self.embeddings_path.exists():
                self._save_embeddings(all_iris, all_vecs, model)

        links = {"created": 0, "removed": 0}
        if link:
            links = self._link_incremental(new_iris, touched, deleted, all_iris, all_vecs, top_k, min_cosine)
        if self._on_embeddings_changed:
            self._on_embeddings_changed()
        return {
            "embedded": len(new_iris),
            "removed_vectors": sum(1 for i in iris if i in drop),
            "total_vectors": len(all_iris),
            "model": model,
            "links": links,
        }

    def _link_incremental(
        self,
        new_iris: list[str],
        touched: list[str],
        deleted: list[str],
        all_iris: list[str],
        all_vecs: np.ndarray,
        top_k: int,
        min_cosine: float,
    ) -> dict[str, int]:
        with self._write_lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30, isolation_level=None)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS cross_kg_links (
                        source_iri TEXT NOT NULL, target_iri TEXT NOT NULL,
                        source_kg TEXT NOT NULL, target_kg TEXT NOT NULL,
                        relation TEXT NOT NULL, score REAL NOT NULL, cosine REAL NOT NULL,
                        csls REAL NOT NULL, sinkhorn REAL NOT NULL, lexical REAL NOT NULL,
                        structural REAL NOT NULL, method TEXT NOT NULL, evidence TEXT NOT NULL,
                        PRIMARY KEY (source_iri, target_iri)
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_cross_kg_source ON cross_kg_links (source_iri, score DESC)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_cross_kg_target ON cross_kg_links (target_iri, score DESC)")
                removed = 0
                for chunk in _chunks(list(deleted)):
                    ph = ",".join("?" for _ in chunk)
                    removed += conn.execute(
                        f"DELETE FROM cross_kg_links WHERE source_iri IN ({ph}) OR target_iri IN ({ph})", (*chunk, *chunk)
                    ).rowcount
                for chunk in _chunks(list(touched)):
                    ph = ",".join("?" for _ in chunk)
                    removed += conn.execute(
                        f"DELETE FROM cross_kg_links WHERE method LIKE 'incremental%' "
                        f"AND (source_iri IN ({ph}) OR target_iri IN ({ph}))",
                        (*chunk, *chunk),
                    ).rowcount

                created = 0
                if new_iris and all_vecs.size:
                    meta = self._entity_rows(conn, all_iris)
                    kgs = np.asarray(
                        [kg_partition_of(i, meta[i]["source_file"] if i in meta else "") for i in all_iris], dtype=object
                    )
                    index = {iri: n for n, iri in enumerate(all_iris)}
                    rows = []
                    for iri in new_iris:
                        n = index[iri]
                        sims = all_vecs @ all_vecs[n]
                        sims[kgs == kgs[n]] = -1.0  # only bridge into other KG partitions
                        k = min(top_k, len(all_iris))
                        cand = np.argpartition(sims, -k)[-k:]
                        for j in cand[np.argsort(sims[cand])[::-1]]:
                            cos = float(sims[j])
                            if cos < min_cosine or all_iris[j] not in meta:
                                continue
                            ev = f"incremental cosine {cos:.3f}"
                            for a, b, ka, kb in ((iri, all_iris[j], kgs[n], kgs[j]), (all_iris[j], iri, kgs[j], kgs[n])):
                                rows.append((a, b, ka, kb, "related", cos, cos, 0.0, 0.0, 0.0, 0.0, "incremental:cosine", ev))
                    before = conn.total_changes
                    conn.executemany(
                        """
                        INSERT OR IGNORE INTO cross_kg_links (
                            source_iri, target_iri, source_kg, target_kg, relation,
                            score, cosine, csls, sinkhorn, lexical, structural, method, evidence
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        rows,
                    )
                    created = conn.total_changes - before
                total = conn.execute("SELECT COUNT(*) FROM cross_kg_links").fetchone()[0]
                conn.execute(
                    "INSERT INTO stats (key, value) VALUES ('cross_kg_links_count', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (str(total),),
                )
                conn.execute("COMMIT")
                return {"created": created, "removed": removed}
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    # ---------------- status + jobs ----------------

    def status(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "db_path": str(self.db_path),
            "db_available": self.available,
            "admin_db_path": str(self.admin_db_path),
            "modes": MODE_HELP,
            "formats": sorted(set(FORMAT_ALIASES.values())),
        }
        if self.available:
            conn = self._read_conn()
            try:
                stats = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM stats")}
                admin_entities = conn.execute(
                    "SELECT COUNT(*) FROM entities WHERE source_file LIKE 'admin/%'"
                ).fetchone()[0]
                info["kg"] = {
                    "total_entities": int(stats.get("total_entities", 0)),
                    "total_triples": int(stats.get("total_triples", 0)),
                    "indexed_at": stats.get("indexed_at"),
                    "admin_updated_at": stats.get("admin_updated_at"),
                    "admin_created_entities": int(admin_entities),
                    "cross_kg_links": int(stats.get("cross_kg_links_count", 0)),
                }
            finally:
                conn.close()
        try:
            info["embeddings"] = self.embeddings_info()
        except Exception as exc:  # corrupt or unreadable npz
            info["embeddings"] = {"error": str(exc)}
        cs = self.list_changesets(limit=5)
        info["changesets_total"] = cs["total"]
        info["recent_changesets"] = cs["changesets"]
        info["jobs"] = sorted(self.jobs.values(), key=lambda j: j["started_at"], reverse=True)[:20]
        return info

    def new_job(self, kind: str, detail: dict[str, Any] | None = None) -> dict[str, Any]:
        job = {
            "id": uuid.uuid4().hex[:12],
            "kind": kind,
            "status": "running",
            "started_at": _now(),
            "finished_at": None,
            "detail": detail or {},
            "result": None,
            "error": None,
        }
        self.jobs[job["id"]] = job
        if len(self.jobs) > 200:
            for old in sorted(self.jobs.values(), key=lambda j: j["started_at"])[:50]:
                self.jobs.pop(old["id"], None)
        return job

    @staticmethod
    def finish_job(job: dict[str, Any], result: Any = None, error: str | None = None) -> None:
        job["finished_at"] = _now()
        job["status"] = "failed" if error else "done"
        job["result"] = result
        job["error"] = error
