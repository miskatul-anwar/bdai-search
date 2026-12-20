"""KGStore tests against the real indexed SQLite + FTS5 database."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.kg_store import KGStore, format_label

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "entity_torch.db"
ADM1_IRI = "https://bike-csecu.com/knowledgegraph/dimensions/geography/tbox#ADM1"


@pytest.fixture(scope="module")
def store() -> KGStore:
    assert DB_PATH.exists(), f"Missing indexed DB at {DB_PATH}"
    return KGStore(DB_PATH)


def test_stats_populated(store: KGStore) -> None:
    stats = store.get_stats()
    assert stats["indexed"] is True
    assert stats["total_entities"] > 50_000
    assert stats["total_triples"] > 300_000
    assert stats["files_indexed"] >= 50
    assert stats["kinds"]["Class"] > 0
    assert stats["kinds"]["Property"] > 0
    assert stats["kinds"]["LevelMember"] > 10_000


def test_exact_iri_match_ranks_first(store: KGStore) -> None:
    res = store.search(ADM1_IRI)
    assert res["exact_iri_match"] == ADM1_IRI
    assert res["total"] >= 1
    top = res["results"][0]
    assert top["iri"] == ADM1_IRI
    assert top["match_type"] == "exact_iri"
    assert top["score"] == 1000.0
    assert top["kind"] == "Class"


def test_iri_prefix_and_fragment_matching(store: KGStore) -> None:
    prefix_res = store.search("https://bike-csecu.com/knowledgegraph/dimensions/sex/")
    assert prefix_res["total"] >= 3
    assert all("dimensions/sex/" in r["iri"] for r in prefix_res["results"][:5])

    frag_res = store.search("Sex#2")
    assert frag_res["total"] >= 1
    assert any(r["iri"].endswith("Sex#2") for r in frag_res["results"])


@pytest.mark.parametrize(
    "bad_query",
    [
        "",
        "   ",
        "OR AND NOT",
        "(foo:bar) -baz*",
        "https://bike-csecu.com/foo#bar?x=1&y=2",
        "'; DROP TABLE entities; --",
        "C++ / #1",
        '"unbalanced',
        "***",
        "a" * 500,
    ],
)
def test_adversarial_and_fts_breaking_queries_never_crash(store: KGStore, bad_query: str) -> None:
    res = store.search(bad_query)
    assert isinstance(res, dict)
    assert isinstance(res["results"], list)
    assert isinstance(res["total"], int)
    assert isinstance(res["facets"], dict)

    sug = store.suggest(bad_query)
    assert isinstance(sug, list)

    triples = store.search_triples(bad_query, limit=10)
    assert isinstance(triples, list)


@pytest.mark.parametrize("kind", ["Class", "Property", "Dataset", "LevelMember", "Observation"])
def test_kind_filtering_strict(store: KGStore, kind: str) -> None:
    res = store.search("ADM", kind=kind, limit=15)
    for item in res["results"]:
        assert item["kind"] == kind


def test_pagination_is_disjoint(store: KGStore) -> None:
    p1 = store.search("ADM", limit=5, offset=0)
    p2 = store.search("ADM", limit=5, offset=5)
    iris1 = {r["iri"] for r in p1["results"]}
    iris2 = {r["iri"] for r in p2["results"]}
    assert len(iris1) == 5
    assert len(iris2) == 5
    assert iris1.isdisjoint(iris2)


def test_get_entity_and_graph_integrity(store: KGStore) -> None:
    ent = store.get_entity(ADM1_IRI)
    assert ent is not None
    assert ent["iri"] == ADM1_IRI
    assert len(ent["types"]) >= 1
    assert len(ent["outgoing"]) >= 1
    assert len(ent["incoming"]) >= 1

    graph = ent["graph"]
    node_ids = {n["id"] for n in graph["nodes"]}
    assert ADM1_IRI in node_ids
    centers = [n for n in graph["nodes"] if n["is_center"]]
    assert len(centers) == 1 and centers[0]["id"] == ADM1_IRI
    for edge in graph["edges"]:
        assert edge["source"] in node_ids
        assert edge["target"] in node_ids
        assert edge["direction"] in ("in", "out")


def test_get_entity_unknown_returns_none(store: KGStore) -> None:
    assert store.get_entity("https://does.not.exist/entity#missing") is None


def test_search_triples(store: KGStore) -> None:
    rows = store.search_triples("ElectricityConnection", limit=15)
    assert len(rows) >= 1
    for r in rows:
        assert "subject" in r and "predicate" in r and "object" in r
        assert isinstance(r["is_literal"], bool)


def test_format_label_cleans_rdflib_blank_nodes() -> None:
    bnode = "n4d6c91bec0d84b2daba1910adab7f696b147"
    assert format_label(bnode, bnode) == "Component #147"
    assert format_label("https://example.org/a#ADM1", "ADM1") == "ADM1"
