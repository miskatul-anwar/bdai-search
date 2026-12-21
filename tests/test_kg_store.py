"""KGStore tests against the real indexed SQLite + FTS5 database."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.kg_store import KGStore, format_label

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "entity_torch.db"
ADM1_IRI = "https://bdai.bike-csecu.com/knowledgegraph/dimensions/geography/tbox#ADM1"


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
    prefix_res = store.search("https://bdai.bike-csecu.com/knowledgegraph/dimensions/sex/")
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


def test_wildcard_browse_datasets(store: KGStore) -> None:
    res = store.search("*", kind="Dataset", limit=50)
    assert res["total"] == 17
    assert len(res["results"]) == 17
    assert all(r["kind"] == "Dataset" for r in res["results"])


def test_tier4_semantic_vector_search_and_hybrid_boost(tmp_path: Path) -> None:
    import numpy as np

    emb_path = tmp_path / "test_emb.npz"
    target_iri = "https://bdai.bike-csecu.com/knowledgegraph/dimensions/drinkingwatersrc/tbox#DrinkingWaterSource"
    other_iri = ADM1_IRI
    # Make target_iri align strongly with query vector [1, 0, 0, 0]
    vectors = np.array(
        [
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
        ],
        dtype=np.float16,
    )
    np.savez_compressed(
        emb_path,
        iris=np.array([target_iri, other_iri], dtype=object),
        vectors=vectors,
        model=np.array(["qwen3-embedding:4b"]),
        dim=np.array([4], dtype=np.int32),
    )

    s = KGStore(DB_PATH, embeddings_path=emb_path)
    # Conceptual query with ZERO keyword overlap -> Tier 4 semantic hit surfaces!
    res_sem = s.search("clean hydration supply", query_embedding=[1.0, 0.0, 0.0, 0.0])
    assert any(r["iri"] == target_iri and r["match_type"] == "semantic" for r in res_sem["results"])
    assert res_sem["results"][0]["iri"] == target_iri

    # Lexical + vector agreement -> tagged "hybrid" and boosted above pure FTS
    res_hyb = s.search("DrinkingWaterSource", query_embedding=[1.0, 0.0, 0.0, 0.0])
    top_hyb = next(r for r in res_hyb["results"] if r["iri"] == target_iri)
    assert top_hyb["score"] > 700.0

    # Tier 1 exact IRI match still takes rank 0 even if query_embedding favors another entity
    res_exact = s.search(ADM1_IRI, query_embedding=[1.0, 0.0, 0.0, 0.0])
    assert res_exact["exact_iri_match"] == ADM1_IRI
    assert res_exact["results"][0]["iri"] == ADM1_IRI
    assert res_exact["results"][0]["score"] == 1000.0

    # Graceful fallback when query_embedding is None
    res_none = s.search("DrinkingWaterSource", query_embedding=None)
    assert res_none["total"] >= 1
