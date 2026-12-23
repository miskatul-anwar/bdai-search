#!/usr/bin/env python3
"""Streaming Turtle parser and SQLite FTS5 indexer for BDAI Search."""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
RDFS_LABEL = "http://www.w3.org/2000/01/rdf-schema#label"
SKOS_PREFLABEL = "http://www.w3.org/2004/02/skos/core#prefLabel"

# The Turtle files are published (and downloaded) under SOURCE_IRI_BASE; the index serves
# every IRI under PUBLIC_IRI_BASE instead, so search results show the BDAI domain.
SOURCE_IRI_BASE = "https://bike-csecu.com/knowledgegraph/"
PUBLIC_IRI_BASE = os.getenv("KG_PUBLIC_IRI_BASE", "https://bdai.bike-csecu.com/knowledgegraph/")

# Document text (ingest/documents.py). Unlike other literals it is indexed whole.
PASSAGE_TEXT = PUBLIC_IRI_BASE + "vocabulary/evidence/tbox#text"
PASSAGE_TEXT_LIMIT = 4000
PASSAGE_SOURCE_GLOB = "datasets/*/abox/passages/*"

KIND_MAP = {
    "http://www.w3.org/2002/07/owl#Class": "Class",
    "http://www.w3.org/2000/01/rdf-schema#Class": "Class",
    "http://www.w3.org/2002/07/owl#DatatypeProperty": "Property",
    "http://www.w3.org/2002/07/owl#ObjectProperty": "Property",
    "http://www.w3.org/1999/02/22-rdf-syntax-ns#Property": "Property",
    "http://purl.org/linked-data/cube#DataSet": "Dataset",
    "http://purl.org/qb4olap/cubes#LevelMember": "LevelMember",
    "http://purl.org/qb4olap/cubes#LevelProperty": "Property",
    "http://purl.org/qb4olap/cubes#Hierarchy": "Class",
    "http://purl.org/qb4olap/cubes#HierarchyStep": "Entity",
    "http://purl.org/qb4olap/cubes#DimensionProperty": "Property",
    "http://purl.org/qb4olap/cubes#MeasureProperty": "Property",
    "http://purl.org/linked-data/cube#Observation": "Observation",
}

KIND_PRIORITY = {
    "Entity": 0,
    "Observation": 1,
    "LevelMember": 2,
    "Dataset": 3,
    "Property": 4,
    "Class": 5,
}

# Tokenizer for Turtle statements (handles full IRIs, prefixed names, triple/single quoted literals, punctuation)
TOKEN_RE = re.compile(
    r"""
    (?P<COMMENT>\#[^\n]*)
    |(?P<IRI><[^>\n]*>)
    |(?P<TLIT>\"\"\"(?:\\.|[^\\])*?\"\"\"(?:@[a-zA-Z\-]+|\^\^<[^>\n]*>|\^\^[A-Za-z0-9_\-]+:[A-Za-z0-9_\-]*)?)
    |(?P<STLIT>'''(?:\\.|[^\\])*?'''(?:@[a-zA-Z\-]+|\^\^<[^>\n]*>|\^\^[A-Za-z0-9_\-]+:[A-Za-z0-9_\-]*)?)
    |(?P<LIT>"(?:\\.|[^"\\\n])*"(?:@[a-zA-Z\-]+|\^\^<[^>\n]*>|\^\^[A-Za-z0-9_\-]+:[A-Za-z0-9_\-]*)?)
    |(?P<SLIT>'(?:\\.|[^'\\\n])*'(?:@[a-zA-Z\-]+|\^\^<[^>\n]*>|\^\^[A-Za-z0-9_\-]+:[A-Za-z0-9_\-]*)?)
    |(?P<DIRECTIVE>@(?:prefix|base))
    |(?P<BLANK>_:[A-Za-z0-9_\-\.]*[A-Za-z0-9_\-])
    |(?P<PUNCT>[;,.])
    |(?P<PNAME>(?:[A-Za-z_][A-Za-z0-9_\-]*)?:(?:[A-Za-z0-9_\-\.%]*[A-Za-z0-9_\-%])?)
    |(?P<WORD>[A-Za-z0-9_\+\-\.]+)
    |(?P<WS>\s+)
    """,
    re.VERBOSE,
)

PREFIX_LINE_RE = re.compile(r"^\s*@?prefix\s+([A-Za-z0-9_\-]*):\s*<([^>]+)>\s*\.?\s*$", re.IGNORECASE)
BASE_LINE_RE = re.compile(r"^\s*@?base\s+<([^>]+)>\s*\.?\s*$", re.IGNORECASE)
CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|[_#\-]+")
ESCAPES = {
    "n": "\n",
    "r": "\r",
    "t": "\t",
    '"': '"',
    "'": "'",
    "\\": "\\",
}
UNESC_RE = re.compile(r"\\([nrt\"'\\])")


def split_iri(iri: str) -> tuple[str, str]:
    if "#" in iri:
        ns, local = iri.rsplit("#", 1)
        return ns + "#", local
    if "/" in iri:
        ns, local = iri.rsplit("/", 1)
        return ns + "/", local
    return "", iri


def make_rebaser(source: str, target: str):
    """Return a function that swaps a leading `source` IRI base for `target`."""
    if not source or not target or source == target:
        return lambda term: term
    cut = len(source)

    def rebase(term: str) -> str:
        return target + term[cut:] if term.startswith(source) else term

    return rebase


def humanize_local(local: str) -> str:
    if not local:
        return local
    text = CAMEL_SPLIT_RE.sub(" ", local).strip()
    return text or local


def unquote_literal(raw: str) -> str:
    if raw.startswith('"""'):
        end = raw.find('"""', 3)
        body = raw[3:end] if end != -1 else raw[3:]
    elif raw.startswith("'''"):
        end = raw.find("'''", 3)
        body = raw[3:end] if end != -1 else raw[3:]
    elif raw.startswith('"'):
        # Find closing unescaped quote
        i = 1
        while i < len(raw):
            if raw[i] == "\\":
                i += 2
                continue
            if raw[i] == '"':
                break
            i += 1
        body = raw[1:i]
    elif raw.startswith("'"):
        i = 1
        while i < len(raw):
            if raw[i] == "\\":
                i += 2
                continue
            if raw[i] == "'":
                break
            i += 1
        body = raw[1:i]
    else:
        body = raw
    if "\\" in body:
        body = UNESC_RE.sub(lambda m: ESCAPES.get(m.group(1), m.group(1)), body)
    return body


def resolve_term(tok_kind: str, tok_val: str, prefixes: dict[str, str], base: str) -> tuple[str, bool]:
    if tok_kind == "IRI":
        inner = tok_val[1:-1]
        if base and "://" not in inner and not inner.startswith("urn:"):
            return base + inner, False
        return inner, False
    if tok_kind == "PNAME":
        pfx, local = tok_val.split(":", 1)
        if pfx in prefixes:
            return prefixes[pfx] + local, False
        return tok_val, False
    if tok_kind == "BLANK":
        return tok_val, False
    if tok_kind in ("LIT", "SLIT", "TLIT", "STLIT"):
        return unquote_literal(tok_val), True
    if tok_kind == "WORD":
        if tok_val == "a":
            return RDF_TYPE, False
        if tok_val in ("true", "false"):
            return tok_val, True
        return tok_val, True
    return tok_val, True


def iter_turtle_blocks(path: Path) -> Iterator[tuple[str, list[tuple[str, str, int]]]]:
    """Stream (subject, [(predicate, object, is_literal), ...]) from a Turtle file in O(1) memory."""
    prefixes: dict[str, str] = {}
    base = ""

    def iter_statements() -> Iterator[str]:
        buf: list[str] = []
        in_triple_dq = False
        in_triple_sq = False
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                stripped = line.lstrip()
                if not buf and not in_triple_dq and not in_triple_sq:
                    if not stripped or stripped.startswith("#"):
                        continue
                    pm = PREFIX_LINE_RE.match(line)
                    if pm:
                        prefixes[pm.group(1)] = pm.group(2)
                        continue
                    bm = BASE_LINE_RE.match(line)
                    if bm:
                        base_val = bm.group(1)
                        yield f"__BASE__:{base_val}"
                        continue
                # Track triple-quote state before checking end-of-statement
                was_in_tdq = in_triple_dq
                was_in_tsq = in_triple_sq
                if '"""' in line:
                    cnt = line.count('"""')
                    if cnt % 2 == 1:
                        in_triple_dq = not in_triple_dq
                if "'''" in line and not in_triple_dq:
                    cnt = line.count("'''")
                    if cnt % 2 == 1:
                        in_triple_sq = not in_triple_sq

                buf.append(line)
                if not in_triple_dq and not in_triple_sq:
                    rs = line.rstrip()
                    if rs.endswith("."):
                        yield "".join(buf)
                        buf.clear()
                    elif "#" in rs:
                        clean = strip_line_comment(rs, start_in_tdq=was_in_tdq, start_in_tsq=was_in_tsq)
                        if clean.rstrip().endswith("."):
                            yield "".join(buf)
                            buf.clear()
        if buf:
            rem = "".join(buf).strip()
            if rem:
                yield rem

    def strip_line_comment(s: str, start_in_tdq: bool = False, start_in_tsq: bool = False) -> str:
        in_dq = False
        in_tdq = start_in_tdq
        in_sq = False
        in_tsq = start_in_tsq
        in_iri = False
        i = 0
        ln = len(s)
        while i < ln:
            if not in_iri:
                if not in_sq and not in_tsq and s.startswith('"""', i):
                    in_tdq = not in_tdq
                    i += 3
                    continue
                if not in_dq and not in_tdq and s.startswith("'''", i):
                    in_tsq = not in_tsq
                    i += 3
                    continue
            ch = s[i]
            if ch == "\\" and (in_dq or in_tdq or in_sq or in_tsq):
                i += 2
                continue
            if not in_iri and not in_tdq and not in_tsq:
                if ch == '"' and not in_sq:
                    in_dq = not in_dq
                elif ch == "'" and not in_dq:
                    in_sq = not in_sq
            if not (in_dq or in_tdq or in_sq or in_tsq):
                if ch == "<":
                    in_iri = True
                elif ch == ">":
                    in_iri = False
                elif ch == "#" and not in_iri:
                    return s[:i]
            i += 1
        return s

    for stmt in iter_statements():
        if stmt.startswith("__BASE__:"):
            base = stmt[9:]
            continue
        tokens: list[tuple[str, str]] = []
        for m in TOKEN_RE.finditer(stmt):
            kind = m.lastgroup
            if kind in ("WS", "COMMENT", None):
                continue
            tokens.append((kind, m.group(0)))
        if not tokens:
            continue
        if tokens[0][0] == "DIRECTIVE" or (tokens[0][0] == "WORD" and tokens[0][1].upper() in ("PREFIX", "BASE")):
            if len(tokens) >= 3 and tokens[0][1].lower().lstrip("@") == "prefix":
                pfx = tokens[1][1].rstrip(":")
                if tokens[2][0] == "IRI":
                    prefixes[pfx] = tokens[2][1][1:-1]
            elif len(tokens) >= 2 and tokens[0][1].lower().lstrip("@") == "base":
                if tokens[1][0] == "IRI":
                    base = tokens[1][1][1:-1]
            continue

        # Parse subject predicate object [ , object ] [ ; predicate object ... ] .
        pos = 0
        n = len(tokens)
        if n < 3:
            continue
        subj_kind, subj_val = tokens[pos]
        subject, subj_is_lit = resolve_term(subj_kind, subj_val, prefixes, base)
        if subj_is_lit:
            continue
        pos += 1
        triples: list[tuple[str, str, int]] = []
        current_pred: str | None = None
        expect = "pred"

        while pos < n:
            tk, tv = tokens[pos]
            pos += 1
            if tk == "PUNCT":
                if tv == ",":
                    expect = "obj"
                elif tv == ";":
                    expect = "pred"
                elif tv == ".":
                    break
                continue
            if expect == "pred":
                pred, _ = resolve_term(tk, tv, prefixes, base)
                current_pred = pred
                expect = "obj"
            else:
                if current_pred is not None:
                    obj, is_lit = resolve_term(tk, tv, prefixes, base)
                    triples.append((current_pred, obj, 1 if is_lit else 0))
                expect = "punct"

        if triples:
            yield subject, triples


def parse_with_rdflib_fallback(path: Path) -> Iterator[tuple[str, list[tuple[str, str, int]]]]:
    from rdflib import Graph, Literal

    g = Graph()
    g.parse(str(path), format="turtle")
    grouped: dict[str, list[tuple[str, str, int]]] = {}
    for s, p, o in g:
        s_str = str(s)
        grouped.setdefault(s_str, []).append((str(p), str(o), 1 if isinstance(o, Literal) else 0))
    for s_str, items in grouped.items():
        yield s_str, items


def create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=OFF;
        PRAGMA temp_store=MEMORY;
        PRAGMA cache_size=-64000;

        DROP TABLE IF EXISTS triples;
        DROP TABLE IF EXISTS entities;
        DROP TABLE IF EXISTS entities_fts;
        DROP TABLE IF EXISTS stats;

        CREATE TABLE entities (
            iri TEXT PRIMARY KEY,
            local_name TEXT NOT NULL,
            label TEXT NOT NULL,
            kind TEXT NOT NULL,
            namespace TEXT NOT NULL,
            source_file TEXT NOT NULL,
            triple_count INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE triples (
            subject TEXT NOT NULL,
            predicate TEXT NOT NULL,
            object TEXT NOT NULL,
            is_literal INTEGER NOT NULL,
            source_file TEXT NOT NULL
        );

        CREATE VIRTUAL TABLE entities_fts USING fts5(
            iri,
            local_name,
            label,
            literals,
            kind,
            namespace,
            tokenize='unicode61'
        );

        CREATE TABLE stats (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        """
    )


_LABEL_WORD_RE = re.compile(r"[A-Za-z]{3,}")


def _label_tokens(text: str) -> set[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text or "")
    return {t.lower()[:5] for t in _LABEL_WORD_RE.findall(spaced)}


def label_rank(local_name: str, label: str) -> tuple[int, int]:
    """Rank candidate labels: more overlap with the IRI local name first, then shorter."""
    return (len(_label_tokens(local_name) & _label_tokens(label)), -len(label))


def pick_label_priority(predicate: str) -> int:
    if predicate in (RDFS_LABEL, SKOS_PREFLABEL):
        return 3
    _, local = split_iri(predicate)
    ll = local.lower()
    if ll == "name":
        return 2
    if ll.endswith("name") or ll.endswith("title") or ll.endswith("label"):
        return 1
    return 0


def index_directory(
    data_dir: Path,
    db_path: Path,
    max_obs_per_file: int,
    iri_base: str = PUBLIC_IRI_BASE,
) -> None:
    t0 = time.perf_counter()
    rebase = make_rebaser(SOURCE_IRI_BASE, iri_base)
    ttl_files = sorted(data_dir.rglob("*.ttl"))
    if not ttl_files:
        raise SystemExit(f"No .ttl files found under {data_dir}")

    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = db_path.with_name(db_path.name + ".tmp")
    if tmp_db.exists():
        tmp_db.unlink()

    conn = sqlite3.connect(str(tmp_db))
    create_schema(conn)

    # entity_map[iri] = [local_name, label, label_prio, kind, namespace, source_file, triple_count, literals_list, lit_len]
    entity_map: dict[str, list] = {}
    triple_batch: list[tuple[str, str, str, int, str]] = []
    BATCH_SIZE = 10_000
    total_triples = 0
    files_indexed = 0
    total_observations = 0

    def flush_triples() -> None:
        if triple_batch:
            conn.executemany(
                "INSERT INTO triples (subject, predicate, object, is_literal, source_file) VALUES (?, ?, ?, ?, ?)",
                triple_batch,
            )
            triple_batch.clear()

    def _has_blank_node_list(path: Path) -> bool:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                sample = fh.read(1_000_000)
            return "[" in sample
        except OSError:
            return False

    def process_file(path: Path) -> tuple[int, int, int]:
        nonlocal total_triples, total_observations
        rel = str(path.relative_to(data_dir)).replace("\\", "/")
        is_obs_file = "/abox/" in rel and rel.startswith("datasets/")
        file_triples = 0
        file_blocks = 0
        file_obs = 0

        def consume(iterator: Iterator[tuple[str, list[tuple[str, str, int]]]]) -> None:
            nonlocal file_triples, file_blocks, file_obs, total_triples, total_observations
            for subject, items in iterator:
                subject = rebase(subject)
                items = [(rebase(p), o if lit else rebase(o), lit) for p, o, lit in items]
                file_blocks += 1
                is_obs = any(p == RDF_TYPE and o.endswith("#Observation") for p, o, _ in items)
                if is_obs_file and is_obs:
                    if max_obs_per_file > 0 and file_obs >= max_obs_per_file:
                        break
                    file_obs += 1
                    total_observations += 1

                ns, local = split_iri(subject)
                entry = entity_map.get(subject)
                if entry is None:
                    entry = [local, humanize_local(local), 0, "Entity", ns, rel, 0, [], 0]
                    entity_map[subject] = entry

                for pred, obj, is_lit in items:
                    triple_batch.append((subject, pred, obj, is_lit, rel))
                    entry[6] += 1
                    file_triples += 1
                    total_triples += 1
                    if not is_lit and pred == RDF_TYPE:
                        mapped = KIND_MAP.get(obj)
                        if mapped and KIND_PRIORITY[mapped] > KIND_PRIORITY[entry[3]]:
                            entry[3] = mapped
                    elif is_lit:
                        lp = pick_label_priority(pred)
                        if lp > 0 and obj.strip():
                            # Prefer higher priority label; on ties prefer the one that best matches the
                            # local name (guards against copy-pasted wrong labels), then the shorter one.
                            if lp > entry[2] or (
                                lp == entry[2]
                                and entry[2] > 0
                                and label_rank(entry[0], obj.strip()) > label_rank(entry[0], entry[1])
                            ):
                                entry[1] = obj.strip()
                                entry[2] = lp
                        if pred == PASSAGE_TEXT:
                            entry[7].append(obj.strip()[:PASSAGE_TEXT_LIMIT])
                        elif entry[8] < 400 and obj.strip():
                            snippet = obj.strip()[:120]
                            entry[7].append(snippet)
                            entry[8] += len(snippet) + 1

                if len(triple_batch) >= BATCH_SIZE:
                    flush_triples()

        size_bytes = path.stat().st_size
        # Small schema/TBox files may use Turtle blank-node lists `[ ... ]` or collections;
        # parse those with rdflib for full W3C Turtle 1.1 fidelity.
        if size_bytes < 1_000_000 and _has_blank_node_list(path):
            consume(parse_with_rdflib_fallback(path))
            return file_blocks, file_triples, file_obs

        try:
            consume(iter_turtle_blocks(path))
        except Exception as exc:
            if size_bytes < 1_000_000:
                print(f"  [WARN] Streaming failed on {rel} ({exc}); falling back to rdflib...", flush=True)
                consume(parse_with_rdflib_fallback(path))
            else:
                raise

        if file_triples == 0 and size_bytes > 0 and size_bytes < 1_000_000:
            print(f"  [WARN] 0 triples from streaming {rel}; trying rdflib fallback...", flush=True)
            consume(parse_with_rdflib_fallback(path))

        return file_blocks, file_triples, file_obs

    print(f"Indexing {len(ttl_files)} Turtle files from {data_dir} -> {db_path} ...", flush=True)
    for idx, ttl in enumerate(ttl_files, start=1):
        rel = str(ttl.relative_to(data_dir)).replace("\\", "/")
        f_t0 = time.perf_counter()
        blocks, n_triples, n_obs = process_file(ttl)
        files_indexed += 1
        dt = time.perf_counter() - f_t0
        obs_note = f" (obs={n_obs})" if n_obs else ""
        print(f"[{idx}/{len(ttl_files)}] {rel:<65} triples={n_triples:>8}{obs_note} ({dt:.2f}s)", flush=True)

    flush_triples()
    conn.commit()

    print(f"Writing {len(entity_map):,} entities + FTS5 index ...", flush=True)
    ent_batch: list[tuple] = []
    fts_batch: list[tuple] = []
    kind_counts: dict[str, int] = {}
    for iri, e in entity_map.items():
        local_name, label, _prio, kind, namespace, source_file, tcount, lit_list, _llen = e
        ent_batch.append((iri, local_name, label, kind, namespace, source_file, tcount))
        fts_batch.append((iri, local_name, label, " ".join(lit_list), kind, namespace))
        kind_counts[kind] = kind_counts.get(kind, 0) + 1
        if len(ent_batch) >= BATCH_SIZE:
            conn.executemany(
                "INSERT INTO entities (iri, local_name, label, kind, namespace, source_file, triple_count) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                ent_batch,
            )
            conn.executemany(
                "INSERT INTO entities_fts (iri, local_name, label, literals, kind, namespace) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                fts_batch,
            )
            ent_batch.clear()
            fts_batch.clear()
    if ent_batch:
        conn.executemany(
            "INSERT INTO entities (iri, local_name, label, kind, namespace, source_file, triple_count) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ent_batch,
        )
        conn.executemany(
            "INSERT INTO entities_fts (iri, local_name, label, literals, kind, namespace) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            fts_batch,
        )
    conn.commit()

    print("Creating B-tree indexes ...", flush=True)
    conn.executescript(
        """
        CREATE INDEX idx_triples_subject ON triples(subject);
        CREATE INDEX idx_triples_object ON triples(object);
        CREATE INDEX idx_entities_local_lower ON entities(local_name COLLATE NOCASE);
        CREATE INDEX idx_entities_kind ON entities(kind);
        """
    )

    stats_rows = [
        ("total_entities", str(len(entity_map))),
        ("total_triples", str(total_triples)),
        ("files_indexed", str(files_indexed)),
        ("total_observations", str(total_observations)),
        ("max_observations_per_file", str(max_obs_per_file)),
        ("indexed_at", datetime.now(timezone.utc).isoformat()),
    ]
    for k, v in sorted(kind_counts.items()):
        stats_rows.append((f"kind_{k}", str(v)))
    conn.executemany("INSERT INTO stats (key, value) VALUES (?, ?)", stats_rows)
    conn.commit()
    conn.execute("PRAGMA optimize;")
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.close()

    # Atomically swap into place
    for suffix in ("-wal", "-shm"):
        old = db_path.with_name(db_path.name + suffix)
        if old.exists():
            old.unlink()
    tmp_db.replace(db_path)

    total_dt = time.perf_counter() - t0
    db_mb = db_path.stat().st_size / (1024 * 1024)
    print(
        f"Indexed {files_indexed} files | {len(entity_map):,} entities | {total_triples:,} triples | "
        f"DB={db_mb:.1f} MB | {total_dt:.2f}s",
        flush=True,
    )
    print(f"Kinds: {kind_counts}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Index downloaded BIKE-CSECU Turtle files into SQLite + FTS5.")
    parser.add_argument("--data-dir", default="data/kg", help="Directory containing .ttl files")
    parser.add_argument("--db", default="data/entity_torch.db", help="Output SQLite DB path")
    parser.add_argument(
        "--max-observations-per-file",
        type=int,
        default=5000,
        help="Cap qb:Observation records per datasets/*/abox/*.ttl file (0 = unlimited).",
    )
    parser.add_argument(
        "--iri-base",
        default=PUBLIC_IRI_BASE,
        help=f"Public IRI base that replaces {SOURCE_IRI_BASE} in the index "
        "(default: $KG_PUBLIC_IRI_BASE or https://bdai.bike-csecu.com/knowledgegraph/).",
    )
    parser.add_argument(
        "--empty",
        action="store_true",
        help="Create an empty index (schema only) to fill through /api/kg-admin instead of from files.",
    )
    args = parser.parse_args()
    if args.empty:
        create_empty_index(Path(args.db))
        print(f"Created empty KG index at {args.db}", flush=True)
        return 0
    index_directory(Path(args.data_dir), Path(args.db), args.max_observations_per_file, args.iri_base)
    return 0


def create_empty_index(db_path: Path) -> None:
    """Schema, indexes and zeroed stats, with no data. Refuses to overwrite an existing index."""
    if db_path.exists():
        raise SystemExit(f"{db_path} already exists; move it away first.")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        create_schema(conn)
        conn.executescript(
            """
            CREATE INDEX idx_triples_subject ON triples(subject);
            CREATE INDEX idx_triples_object ON triples(object);
            CREATE INDEX idx_entities_local_lower ON entities(local_name COLLATE NOCASE);
            CREATE INDEX idx_entities_kind ON entities(kind);
            """
        )
        conn.executemany(
            "INSERT INTO stats (key, value) VALUES (?, ?)",
            [
                ("total_entities", "0"),
                ("total_triples", "0"),
                ("files_indexed", "0"),
                ("total_observations", "0"),
                ("indexed_at", datetime.now(timezone.utc).isoformat()),
            ],
        )
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
