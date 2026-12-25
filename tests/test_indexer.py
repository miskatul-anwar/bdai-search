"""Streaming Turtle parser parity checks against rdflib + edge cases + mini-index tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from rdflib import Graph, Literal

from app.kg_admin import parse_input
from scripts.index_kg import index_directory, iter_turtle_blocks, parse_with_rdflib_fallback

PROJECT_ROOT = Path(__file__).resolve().parent.parent
KG_DIR = PROJECT_ROOT / "data" / "kg"

REAL_TTL_FILES = [
    "dimensions/geography/tbox.ttl",
    "dimensions/sex/abox/Sex.ttl",
    "dimensions/geography/abox/ADM1.ttl",
    "datasets/socioeconomic/tbox.ttl",
]


def _streaming_triples(path: Path) -> set[tuple[str, str, str, int]]:
    out: set[tuple[str, str, str, int]] = set()
    for subj, items in iter_turtle_blocks(path):
        for pred, obj, is_lit in items:
            out.add((subj, pred, obj, int(is_lit)))
    return out


def _rdflib_triples(path: Path) -> set[tuple[str, str, str, int]]:
    g = Graph()
    g.parse(str(path), format="turtle")
    out: set[tuple[str, str, str, int]] = set()
    for s, p, o in g:
        out.add((str(s), str(p), str(o), 1 if isinstance(o, Literal) else 0))
    return out


@pytest.mark.parametrize("rel_path", REAL_TTL_FILES)
def test_streaming_parser_exact_parity_with_rdflib(rel_path: str) -> None:
    path = KG_DIR / rel_path
    assert path.exists(), f"Missing downloaded file: {path}"
    rdf_set = _rdflib_triples(path)
    if "[" in path.read_text(encoding="utf-8", errors="replace"):
        # Files with Turtle blank-node lists route through rdflib in index_kg.py.
        # Canonicalize ephemeral blank-node IDs when comparing two separate parses.
        def canon(triples: set[tuple[str, str, str, int]]) -> set[tuple[str, str, str, int]]:
            def c(val: str, is_lit: int) -> str:
                if is_lit == 0 and "://" not in val:
                    return "_:BNODE"
                return val
            return {(c(s, 0), p, c(o, lit), lit) for s, p, o, lit in triples}

        fb_set: set[tuple[str, str, str, int]] = set()
        for subj, items in parse_with_rdflib_fallback(path):
            for pred, obj, is_lit in items:
                fb_set.add((subj, pred, obj, int(is_lit)))
        assert len(fb_set) == len(rdf_set)
        assert canon(fb_set) == canon(rdf_set)
        return
    stream_set = _streaming_triples(path)
    only_stream = stream_set - rdf_set
    only_rdf = rdf_set - stream_set
    assert not only_stream and not only_rdf, (
        f"Parity mismatch on {rel_path}: "
        f"{len(only_stream)} only in streaming (sample: {list(only_stream)[:3]}), "
        f"{len(only_rdf)} only in rdflib (sample: {list(only_rdf)[:3]})"
    )


def test_indexed_db_has_no_trailing_dot_iri_corruption() -> None:
    db_path = PROJECT_ROOT / "data" / "entity_torch.db"
    conn = sqlite3.connect(str(db_path))
    try:
        bad_iris = conn.execute(
            "SELECT iri FROM entities WHERE iri LIKE '%.' LIMIT 5"
        ).fetchall()
        assert bad_iris == [], f"Found corrupted trailing-dot IRIs: {bad_iris}"
        bad_objs = conn.execute(
            "SELECT subject, predicate, object FROM triples WHERE is_literal = 0 AND object LIKE '%.' LIMIT 5"
        ).fetchall()
        assert bad_objs == [], f"Found corrupted trailing-dot object IRIs: {bad_objs}"
        # Every fact of the file is indexed. Merging files skips a triple another file already
        # brought in, so named triples may be credited to either; blank nodes are never shared.
        rel = "datasets/socioeconomic/tbox.ttl"
        parsed = parse_input((KG_DIR / rel).read_text(encoding="utf-8"), filename=rel)
        assert len(set(parsed.triples)) == 1595
        named = {t for t in parsed.triples if "://" in t[0] and (t[3] or "://" in t[2])}
        missing = [
            t
            for t in named
            if not conn.execute(
                "SELECT 1 FROM triples WHERE subject = ? AND predicate = ? AND object = ? AND is_literal = ?", t
            ).fetchone()
        ]
        assert missing == []
        blank = conn.execute(
            "SELECT COUNT(*) FROM triples WHERE source_file = ? "
            "AND (subject NOT LIKE '%://%' OR (is_literal = 0 AND object NOT LIKE '%://%'))",
            (rel,),
        ).fetchone()[0]
        assert blank == len(set(parsed.triples)) - len(named)
    finally:
        conn.close()


def test_parser_edge_cases(tmp_path: Path) -> None:
    ttl = tmp_path / "edge.ttl"
    ttl.write_text(
        '''
@prefix ex: <https://example.org/ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@base <https://example.org/base/> .

# Full line comment
<Thing1> a ex:Widget ; # inline comment after semicolon
    rdfs:label "Widget #1 with \\"quotes\\"\\nand newline"@en ;
    ex:count "42"^^<http://www.w3.org/2001/XMLSchema#integer> ;
    ex:tag "alpha", "beta" ;
    ex:note """Line one
Line two with # hash.""" . # trailing comment after period

ex:Widget a <http://www.w3.org/2002/07/owl#Class> ;
    rdfs:label "Widget Class" .

# Repeated subject block merges triples
ex:Widget ex:alias "Gizmo" .
''',
        encoding="utf-8",
    )

    stream_set = _streaming_triples(ttl)
    rdf_set = _rdflib_triples(ttl)
    assert stream_set == rdf_set, (
        f"Edge-case mismatch!\nOnly streaming: {stream_set - rdf_set}\nOnly rdflib: {rdf_set - stream_set}"
    )


def test_index_directory_caps_observations_and_populates_fts(tmp_path: Path) -> None:
    data_dir = tmp_path / "kg"
    (data_dir / "dimensions" / "demo").mkdir(parents=True)
    (data_dir / "datasets" / "demo" / "abox").mkdir(parents=True)

    (data_dir / "dimensions" / "demo" / "tbox.ttl").write_text(
        """
<https://example.org/demo#Region>
    a <http://www.w3.org/2002/07/owl#Class> ;
    <http://www.w3.org/2000/01/rdf-schema#label> "Demo Region" .
""",
        encoding="utf-8",
    )

    obs_blocks = []
    for i in range(5):
        obs_blocks.append(
            f"""
<https://example.org/obs#{i}>
    a <http://purl.org/linked-data/cube#Observation> ;
    <https://example.org/demo#value> "{100 + i}" .
"""
        )
    (data_dir / "datasets" / "demo" / "abox" / "DemoObs.ttl").write_text("\n".join(obs_blocks), encoding="utf-8")

    db_path = tmp_path / "test.db"
    index_directory(data_dir, db_path, max_obs_per_file=2)

    conn = sqlite3.connect(str(db_path))
    try:
        stats = dict(conn.execute("SELECT key, value FROM stats").fetchall())
        assert stats["total_observations"] == "2"
        assert stats["total_entities"] == "3"  # 1 class + 2 observations
        assert stats["files_indexed"] == "2"
        fts_hits = conn.execute(
            "SELECT iri FROM entities_fts WHERE entities_fts MATCH '\"Demo\"*'"
        ).fetchall()
        assert [r[0] for r in fts_hits] == ["https://example.org/demo#Region"]
    finally:
        conn.close()


def test_index_directory_rebases_source_iris_to_public_base(tmp_path: Path) -> None:
    data_dir = tmp_path / "kg"
    (data_dir / "dimensions" / "demo").mkdir(parents=True)
    (data_dir / "dimensions" / "demo" / "tbox.ttl").write_text(
        """
@prefix demo: <https://bike-csecu.com/knowledgegraph/dimensions/demo/tbox#> .
demo:ADM5
    a <http://www.w3.org/2002/07/owl#Class> ;
    <http://www.w3.org/2000/01/rdf-schema#subClassOf> demo:ADM4 ;
    demo:note "https://bike-csecu.com/knowledgegraph/ stays as text" ;
    <http://www.w3.org/2000/01/rdf-schema#label> "Union" .
""",
        encoding="utf-8",
    )
    db_path = tmp_path / "test.db"
    index_directory(data_dir, db_path, max_obs_per_file=0, iri_base="https://bdai.example.org/knowledgegraph/")

    new = "https://bdai.example.org/knowledgegraph/dimensions/demo/tbox#"
    conn = sqlite3.connect(str(db_path))
    try:
        ent = conn.execute("SELECT iri, namespace FROM entities").fetchall()
        assert ent == [(new + "ADM5", new)]
        triples = set(conn.execute("SELECT predicate, object, is_literal FROM triples").fetchall())
        assert ("http://www.w3.org/2000/01/rdf-schema#subClassOf", new + "ADM4", 0) in triples
        assert (new + "note", "https://bike-csecu.com/knowledgegraph/ stays as text", 1) in triples
        assert not any("//bike-csecu.com/knowledgegraph/" in p for p, _, _ in triples)
        assert not any("//bike-csecu.com/knowledgegraph/" in o for _, o, lit in triples if not lit)
    finally:
        conn.close()


def test_download_selects_named_datasets() -> None:
    from scripts.download_kg import select_datasets

    files = ["datasets/s/abox/PopBySex.ttl", "datasets/s/abox/PopBySexLiteracy.ttl", "datasets/s/tbox.ttl", "dimensions/sex/abox/Sex.ttl"]
    assert select_datasets(files, ["PopBySex", "PopBySex"]) == ["datasets/s/abox/PopBySex.ttl"]
    with pytest.raises(SystemExit, match="No such dataset: Sex"):
        select_datasets(files, ["Sex"])
