"""Tests for Cross-KG entity linking (CSLS, Sinkhorn OT, lexical, structural) and federated search."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, patch

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import main as app_main
from app.kg_linker import (
    CONCEPT_ALIASES,
    detect_concepts,
    kg_label_of,
    kg_partition_of,
    pair_allowed,
    sinkhorn_with_dustbin,
)
from app.kg_store import KGStore

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "entity_torch.db"
DISABILITY_ALL_IRI = "https://bdai.bike-csecu.com/knowledgegraph/dimensions/disabilitytype/tbox#DisabilityTypeAll"
SCHOOL_AGE_IRI = "https://bdai.bike-csecu.com/knowledgegraph/dimensions/agegroup/tbox#SchoolAgeGroup"
CHITTAGONG_IRI = "https://bdai.bike-csecu.com/knowledgegraph/dimensions/geography/abox/ADM2#2015"
ADM1_IRI = "https://bdai.bike-csecu.com/knowledgegraph/dimensions/geography/tbox#ADM1"


@pytest.fixture(scope="module")
def store() -> KGStore:
    assert DB_PATH.exists(), f"Missing indexed DB at {DB_PATH}"
    return KGStore(DB_PATH)


@pytest.fixture(scope="module")
def client() -> TestClient:
    with (
        patch.object(app_main.tunnel, "start", return_value=False),
        patch.object(app_main.tunnel, "stop", return_value=None),
        patch.object(app_main.ollama, "unload", new=AsyncMock(return_value={"unloaded": False})),
    ):
        with TestClient(app_main.app) as c:
            yield c


def test_kg_partition_and_label_helpers() -> None:
    assert kg_partition_of(DISABILITY_ALL_IRI, "datasets/socioeconomic/tbox.ttl") == "dimensions/disabilitytype"
    assert kg_partition_of(
        "https://bdai.bike-csecu.com/knowledgegraph/datasets/socioeconomic/tbox#PopByAdm5ResAge",
        "datasets/socioeconomic/tbox.ttl",
    ) == "datasets/socioeconomic"
    assert kg_partition_of("https://example.org/x", "dimensions/sex/abox/Sex.ttl") == "dimensions/sex"
    assert kg_partition_of("https://example.org/x", "") == "core"

    assert kg_label_of("dimensions/disabilitytype") == "Disability Type"
    assert kg_label_of("datasets/socioeconomic") == "Socioeconomic Datasets"
    assert kg_label_of("dimensions/new_custom_dim") == "New Custom Dim"


def test_sinkhorn_with_dustbin_unbalanced_shapes() -> None:
    rng = np.random.default_rng(7)
    sim = rng.uniform(0.3, 0.95, size=(7, 91))
    p = sinkhorn_with_dustbin(sim, eps=0.05, dust_val=0.68, n_iters=30)
    assert p.shape == (7, 91)
    assert np.all(np.isfinite(p))
    assert np.all(p >= 0.0)
    # Row and column sums excluding dustbin must never exceed 1.0 (+ tolerance)
    assert np.all(p.sum(axis=1) <= 1.0 + 1e-4)
    assert np.all(p.sum(axis=0) <= 1.0 + 1e-4)

    # Identical 1-to-1 diagonal affinity concentrates mass on diagonal
    diag = np.eye(4) * 0.95 + 0.05
    p_diag = sinkhorn_with_dustbin(diag, eps=0.05, dust_val=0.60, n_iters=40)
    assert np.all(np.argmax(p_diag, axis=1) == np.arange(4))


def test_materialized_cross_kg_links_integrity() -> None:
    conn = sqlite3.connect(f"file:{DB_PATH.resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        p_count = conn.execute("SELECT COUNT(*) FROM kg_partitions").fetchone()[0]
        assert p_count == 19

        total_links = conn.execute("SELECT COUNT(*) FROM cross_kg_links").fetchone()[0]
        assert total_links >= 200

        same_kg = conn.execute("SELECT COUNT(*) FROM cross_kg_links WHERE source_kg = target_kg").fetchone()[0]
        assert same_kg == 0

        bad_score = conn.execute(
            "SELECT COUNT(*) FROM cross_kg_links WHERE score < 0.0 OR score > 1.0"
        ).fetchone()[0]
        assert bad_score == 0

        dis_targets = [
            r["target_kg"]
            for r in conn.execute(
                "SELECT target_kg FROM cross_kg_links WHERE source_iri = ?",
                (DISABILITY_ALL_IRI,),
            ).fetchall()
        ]
        assert "datasets/socioeconomic" in dis_targets

        school_targets = [
            r["target_iri"]
            for r in conn.execute(
                "SELECT target_iri FROM cross_kg_links WHERE source_iri = ?",
                (SCHOOL_AGE_IRI,),
            ).fetchall()
        ]
        assert any("schoolAgeHierarchy" in t for t in school_targets)

        chitt_rows = conn.execute(
            """
            SELECT e.label FROM cross_kg_links l
            JOIN entities e ON e.iri = l.target_iri
            WHERE l.source_iri = ?
            """,
            (CHITTAGONG_IRI,),
        ).fetchall()
        labels = {r["label"].lower() for r in chitt_rows}
        assert "yes" not in labels and "no" not in labels
    finally:
        conn.close()


def test_federated_search_facets_filtering_and_expansion(store: KGStore) -> None:
    res = store.search("disability", limit=25, federated=True)
    assert res["total"] >= 1
    assert "kg_facets" in res and len(res["kg_facets"]) >= 2
    assert res["federation"]["enabled"] is True
    assert res["federation"]["total_kgs"] == 19
    assert "wikidata" not in res

    # Filtering by KG partition strictly constrains results
    kg_only = store.search("disability", kg="dimensions/disabilitytype", limit=25, federated=True)
    assert kg_only["total"] >= 1
    assert all(r["kg_id"] == "dimensions/disabilitytype" for r in kg_only["results"])

    # Exact IRI match stays locked at rank #1 with score 1000.0 even when federated=True
    exact = store.search(ADM1_IRI, federated=True)
    assert exact["exact_iri_match"] == ADM1_IRI
    assert exact["results"][0]["iri"] == ADM1_IRI
    assert exact["results"][0]["score"] == 1000.0

    # Non-federated search never returns cross_kg expanded hits
    non_fed = store.search("disability", limit=25, federated=False)
    assert all(r["match_type"] != "cross_kg" for r in non_fed["results"])


def test_federated_api_contracts(client: TestClient) -> None:
    kgs_resp = client.get("/api/kgs")
    assert kgs_resp.status_code == 200
    kgs_body = kgs_resp.json()
    assert kgs_body["total_partitions"] == 19
    assert len(kgs_body["partitions"]) == 19
    assert kgs_body["total_links"] >= 200

    links_resp = client.get("/api/links", params={"iri": DISABILITY_ALL_IRI})
    assert links_resp.status_code == 200
    links_body = links_resp.json()
    assert links_body["iri"] == DISABILITY_ALL_IRI
    assert len(links_body["links"]) >= 1
    assert all("target_iri" in lk and "target_kg_label" in lk and "signals" in lk for lk in links_body["links"])

    ent_resp = client.get("/api/entity", params={"iri": DISABILITY_ALL_IRI})
    assert ent_resp.status_code == 200
    ent = ent_resp.json()
    assert ent["kg_id"] == "dimensions/disabilitytype"
    assert ent["kg_label"] == "Disability Type"
    assert len(ent["cross_kg_links"]) >= 1
    assert "wikidata" not in ent
    for edge in ent["graph"]["edges"]:
        assert edge["direction"] in ("in", "out")

    search_resp = client.get("/api/search", params={"q": "disability", "kg": "datasets/socioeconomic"})
    assert search_resp.status_code == 200
    sbody = search_resp.json()
    assert "kg_facets" in sbody and "federation" in sbody
    assert "wikidata" not in sbody
    assert all(r["kg_id"] == "datasets/socioeconomic" for r in sbody["results"])


def test_concept_detection_prefers_longest_contiguous_phrase() -> None:
    index = {k: set(v) for k, v in CONCEPT_ALIASES.items()}
    index["dimensions/householdtype"] = {("household", "type")}
    index["dimensions/householdsize"] = {("household", "size")}
    assert detect_concepts("householdStructureTypeHierarchy Hierarchy of Household Structure type", index) == {
        "dimensions/householdstructure"
    }
    assert detect_concepts("PopByAdm5ResLivpos", index) == {
        "dimensions/geography",
        "dimensions/residence",
        "dimensions/livingposition",
    }
    assert detect_concepts("numberOfHousehold Number of Household", index) == set()


def test_pair_gate_rejects_attribute_and_unlisted_member_links() -> None:
    concept = {"dimensions/maritalstatus"}
    # No shared concept -> rejected even with high embedding similarity
    assert not pair_allowed("level", "hierarchy", set(), set(), set(), "", "")
    # Id/name attributes never link across KGs without a structural edge
    assert not pair_allowed("attribute", "dimension", concept, set(), set(), "", "")
    # A member links only to the dimension/hierarchy that names it
    dim_toks = {"marital", "status", "never", "married", "widowed", "divorced"}
    assert pair_allowed("member", "dimension", concept, {"divorced"}, dim_toks, "Divorced", "")
    assert not pair_allowed("member", "dataset", concept, {"divorced"}, dim_toks, "Divorced", "")
    assert not pair_allowed("member", "dimension", concept, {"separated"}, dim_toks, "Separated", "")


def test_no_non_structural_links_between_dimension_kgs() -> None:
    conn = sqlite3.connect(f"file:{DB_PATH.resolve()}?mode=ro", uri=True)
    try:
        bad = conn.execute(
            """
            SELECT COUNT(*) FROM cross_kg_links
            WHERE source_kg LIKE 'dimensions/%' AND target_kg LIKE 'dimensions/%' AND relation != 'bridge'
            """
        ).fetchone()[0]
        assert bad == 0
        # Every non-bridge link must cite a shared concept
        uncited = conn.execute(
            "SELECT COUNT(*) FROM cross_kg_links WHERE relation != 'bridge' AND evidence NOT LIKE '%concept:%'"
        ).fetchone()[0]
        assert uncited == 0
    finally:
        conn.close()
