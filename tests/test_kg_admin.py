"""KG admin section: ingest, validate, diff, merge/patch/replace/delete, changesets, revert,
replay, incremental embedding + web linking. Runs against a throwaway mini index."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.kg_admin import KGAdmin, KGAdminError, KGConflictError, parse_input
from app.kg_admin_api import build_router
from app.kg_store import KGStore
from scripts.index_kg import index_directory

BASE = "https://bdai.bike-csecu.com/knowledgegraph/"
SEX = BASE + "dimensions/sex/abox/Sex#"
SEX_TBOX = BASE + "dimensions/sex/tbox#"
DS = BASE + "datasets/demo/tbox#"
RDFS_LABEL = "http://www.w3.org/2000/01/rdf-schema#label"
TOKEN = "test-token"

SEX_TTL = """
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix qb4o: <http://purl.org/qb4olap/cubes#> .
@prefix sx: <https://bike-csecu.com/knowledgegraph/dimensions/sex/tbox#> .

<https://bike-csecu.com/knowledgegraph/dimensions/sex/abox/Sex#1> a qb4o:LevelMember ;
    rdfs:label "Male" ;
    qb4o:memberOf sx:Sex .

<https://bike-csecu.com/knowledgegraph/dimensions/sex/abox/Sex#2> a qb4o:LevelMember ;
    rdfs:label "Female" ;
    qb4o:memberOf sx:Sex .
"""

DS_TTL = """
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .

<https://bike-csecu.com/knowledgegraph/datasets/demo/tbox#Gender> a owl:Class ;
    rdfs:label "Gender of household head" .
"""


def fake_vector(text: str, dim: int = 16) -> list[float]:
    """Deterministic embedding: entities mentioning 'gender' or 'female' cluster together."""
    low = text.lower()
    seed = int(hashlib.sha1(low.encode()).hexdigest()[:8], 16)
    rng = np.random.default_rng(seed)
    v = rng.normal(0, 0.05, dim)
    if "female" in low or "gender" in low or "woman" in low:
        v[0] += 1.0
    if "male" in low.replace("female", ""):
        v[1] += 1.0
    return v.tolist()


async def fake_embed(texts: list[str]) -> list[list[float]]:
    return [fake_vector(t) for t in texts]


@pytest.fixture()
def env(tmp_path: Path):
    kg = tmp_path / "kg"
    (kg / "dimensions" / "sex" / "abox").mkdir(parents=True)
    (kg / "datasets" / "demo").mkdir(parents=True)
    (kg / "dimensions" / "sex" / "abox" / "Sex.ttl").write_text(SEX_TTL, encoding="utf-8")
    (kg / "datasets" / "demo" / "tbox.ttl").write_text(DS_TTL, encoding="utf-8")
    db = tmp_path / "kg.db"
    index_directory(kg, db, max_obs_per_file=0)
    store = KGStore(db, tmp_path / "emb.npz")
    admin = KGAdmin(db, tmp_path / "admin.db", tmp_path / "emb.npz", "fake-embed", store.reload_embeddings)
    return admin, store, db


def _ttl(body: str) -> str:
    return (
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
        "@prefix qb4o: <http://purl.org/qb4olap/cubes#> .\n"
        "@prefix skos: <http://www.w3.org/2004/02/skos/core#> .\n" + body
    )


def _fts_hits(db: Path, term: str) -> list[str]:
    conn = sqlite3.connect(db)
    try:
        return [r[0] for r in conn.execute("SELECT iri FROM entities_fts WHERE entities_fts MATCH ?", (term,))]
    finally:
        conn.close()


# --------------------------------------------------------------------------- parsing


def test_parse_formats_and_rebase() -> None:
    ttl = parse_input(_ttl('<https://bike-csecu.com/knowledgegraph/x#A> rdfs:label "A" .'))
    assert ttl.format == "turtle"
    assert ttl.triples == [(BASE + "x#A", RDFS_LABEL, "A", 1)]

    nt = parse_input(f'<{BASE}x#B> <{RDFS_LABEL}> "B" .\n', fmt="nt")
    assert nt.triples == [(BASE + "x#B", RDFS_LABEL, "B", 1)]

    simple = parse_input(
        json.dumps(
            {
                "prefixes": {"ex": "https://example.org/"},
                "entities": [
                    {
                        "iri": "bdai:x#C",
                        "label": "C",
                        "type": "owl:Class",
                        "properties": {"ex:rel": [{"iri": "ex:D"}, "lit", 3, True]},
                    }
                ],
            }
        )
    )
    assert simple.format == "simple"
    assert set(simple.triples) == {
        (BASE + "x#C", RDFS_LABEL, "C", 1),
        (BASE + "x#C", "http://www.w3.org/1999/02/22-rdf-syntax-ns#type", "http://www.w3.org/2002/07/owl#Class", 0),
        (BASE + "x#C", "https://example.org/rel", "https://example.org/D", 0),
        (BASE + "x#C", "https://example.org/rel", "lit", 1),
        (BASE + "x#C", "https://example.org/rel", "3", 1),
        (BASE + "x#C", "https://example.org/rel", "true", 1),
    }

    jsonld = parse_input(json.dumps({"@id": BASE + "x#E", RDFS_LABEL: "E"}))
    assert jsonld.format == "json-ld"
    assert jsonld.triples == [(BASE + "x#E", RDFS_LABEL, "E", 1)]


@pytest.mark.parametrize(
    "content,fmt",
    [("   ", None), ("<a> <b> .", "turtle"), ("{not json", "json"), ('{"entities":[{"label":"x"}]}', "json"), ("x", "docx")],
)
def test_parse_rejects_bad_input(content: str, fmt: str | None) -> None:
    with pytest.raises(KGAdminError):
        parse_input(content, fmt=fmt)


# --------------------------------------------------------------------------- validate + diff


def test_validate_reports_new_entities_and_unknown_predicates(env) -> None:
    admin, _, _ = env
    parsed = parse_input(_ttl(f'<{SEX}3> <https://example.org/weird> "x" .\n<{SEX}1> rdfs:label "Man" .'))
    rep = admin.validate(parsed)
    assert rep["valid"] is True
    assert rep["new_subjects"] == 1 and rep["existing_subjects"] == 1
    msgs = " | ".join(i["message"] for i in rep["issues"])
    assert "no rdf:type" in msgs
    assert "not used anywhere" in msgs


def test_diff_modes(env) -> None:
    admin, _, _ = env
    parsed = parse_input(_ttl(f'<{SEX}1> rdfs:label "Man" ; skos:altLabel "M" .'))

    merge = admin.diff(parsed, "merge")["summary"]
    assert (merge["triples_added"], merge["triples_removed"], merge["modified_entities"]) == (2, 0, 1)

    patch = admin.diff(parsed, "patch")
    assert (patch["summary"]["triples_added"], patch["summary"]["triples_removed"]) == (2, 1)
    ent = patch["entities"][0]
    assert ent["label_before"] == "Male" and ent["label_after"] == "Man"
    assert ent["removed"] == [{"predicate": RDFS_LABEL, "object": "Male", "is_literal": True}]

    replace = admin.diff(parsed, "replace")["summary"]
    assert (replace["triples_added"], replace["triples_removed"]) == (2, 3)

    delete = admin.diff(parse_input(_ttl(f'<{SEX}1> rdfs:label "Male", "Nope" .')), "delete")
    assert delete["summary"]["triples_removed"] == 1 and delete["summary"]["not_found"] == 1

    unchanged = admin.diff(parse_input(_ttl(f'<{SEX}1> rdfs:label "Male" .')), "merge")["summary"]
    assert unchanged["has_changes"] is False and unchanged["unchanged_entities"] == 1


def test_compare_two_documents() -> None:
    old = parse_input(_ttl(f'<{SEX}1> rdfs:label "Male" .\n<{SEX}2> rdfs:label "Female" .'))
    new = parse_input(_ttl(f'<{SEX}1> rdfs:label "Man" .\n<{SEX}9> rdfs:label "Other" .'))
    res = KGAdmin.compare(old, new)
    assert res["summary"] == {
        "subjects": 3,
        "added_entities": 1,
        "removed_entities": 1,
        "modified_entities": 1,
        "unchanged_entities": 0,
        "triples_added": 2,
        "triples_removed": 2,
    }


# --------------------------------------------------------------------------- apply


def test_merge_new_entity_is_searchable_and_counted(env) -> None:
    admin, store, db = env
    before = store.get_stats()
    res = admin.apply(
        parse_input(_ttl(f'<{SEX}9> a qb4o:LevelMember ; rdfs:label "Third gender" ; qb4o:memberOf <{SEX_TBOX}Sex> .')),
        "merge",
        source="unit",
        author="tester",
    )
    assert res["applied"] is True
    assert res["changeset"]["triples_added"] == 3
    assert res["diff"]["summary"]["new_entities"] == 1

    ent = store.get_entity(SEX + "9")
    assert ent is not None and ent["label"] == "Third gender" and ent["kind"] == "LevelMember"
    assert any(r["iri"] == SEX + "9" for r in store.search("Third gender")["results"])
    assert _fts_hits(db, '"Third"') == [SEX + "9"]

    after = store.get_stats()
    assert after["total_entities"] == before["total_entities"] + 1
    assert after["total_triples"] == before["total_triples"] + 3
    assert after["kinds"]["LevelMember"] == before["kinds"]["LevelMember"] + 1

    again = admin.apply(parse_input(_ttl(f'<{SEX}9> rdfs:label "Third gender" .')), "merge")
    assert again["applied"] is False


def test_patch_updates_label_and_fts(env) -> None:
    admin, store, db = env
    admin.apply(parse_input(_ttl(f'<{SEX}1> rdfs:label "Man" .')), "patch")
    ent = store.get_entity(SEX + "1")
    assert ent["label"] == "Man"
    assert _fts_hits(db, '"Man"') == [SEX + "1"]
    assert _fts_hits(db, '"Male"') == []
    # other predicates survive a patch
    raw = admin.get_entity_raw(SEX + "1")
    assert len(raw["triples"]) == 3


def test_replace_down_to_nothing_deletes_entity(env) -> None:
    admin, store, _ = env
    before = store.get_stats()["total_entities"]
    res = admin.apply(parse_input(_ttl(f'<{SEX}2> rdfs:label "Female" ; a qb4o:LevelMember ; qb4o:memberOf <{SEX_TBOX}Sex> .')), "delete")
    assert res["changeset"]["entities_deleted"] == [SEX + "2"]
    assert store.get_entity(SEX + "2") is None
    assert store.get_stats()["total_entities"] == before - 1


def test_delete_entity_with_cascade_and_revert(env) -> None:
    admin, store, _ = env
    admin.apply(parse_input(_ttl(f'<{DS}Gender> skos:related <{SEX}2> .')), "merge")
    res = admin.delete_entity(SEX + "2", cascade=True, author="tester")
    removed_subjects = {e["iri"] for e in res["diff"]["entities"] if e["removed_count"]}
    assert removed_subjects == {SEX + "2", DS + "Gender"}
    assert store.get_entity(SEX + "2") is None

    with pytest.raises(KeyError):
        admin.delete_entity(SEX + "2")

    rev = admin.revert(res["changeset"]["id"])
    assert rev["changeset"]["reverts"] == res["changeset"]["id"]
    assert store.get_entity(SEX + "2")["label"] == "Female"
    raw = admin.get_entity_raw(DS + "Gender")
    assert any(t["object"] == SEX + "2" for t in raw["triples"])
    # restored triples keep their original source file
    assert {t["source_file"] for t in admin.get_entity_raw(SEX + "2")["triples"]} == {"dimensions/sex/abox/Sex.ttl"}

    with pytest.raises(KGConflictError):
        admin.revert(res["changeset"]["id"])


def test_revert_refuses_when_later_changes_touch_same_entity(env) -> None:
    admin, store, _ = env
    first = admin.apply(parse_input(_ttl(f'<{SEX}1> rdfs:label "Man" .')), "patch")
    admin.apply(parse_input(_ttl(f'<{SEX}1> skos:altLabel "M" .')), "merge")
    with pytest.raises(KGConflictError):
        admin.revert(first["changeset"]["id"])
    admin.revert(first["changeset"]["id"], force=True)
    assert store.get_entity(SEX + "1")["label"] == "Male"


def test_changeset_log_and_entity_history(env) -> None:
    admin, _, _ = env
    a = admin.apply(parse_input(_ttl(f'<{SEX}1> rdfs:label "Man" .')), "patch", source="s1", message="rename")
    admin.apply(parse_input(_ttl(f'<{SEX}2> skos:altLabel "F" .')), "merge", source="s2")
    listing = admin.list_changesets()
    assert listing["total"] == 2
    assert [c["source"] for c in listing["changesets"]] == ["admin/s2", "admin/s1"]
    assert admin.list_changesets(subject=SEX + "1")["total"] == 1

    cs = admin.get_changeset(a["changeset"]["id"])
    assert cs["message"] == "rename"
    assert {(o["op"], o["object"]) for o in cs["ops"]} == {("remove", "Male"), ("add", "Man")}
    assert admin.get_entity_raw(SEX + "1")["history"][0]["id"] == a["changeset"]["id"]


def test_replay_restores_admin_edits_after_reindex(env, tmp_path: Path) -> None:
    admin, store, db = env
    admin.apply(parse_input(_ttl(f'<{SEX}9> a qb4o:LevelMember ; rdfs:label "Other" .')), "merge")
    admin.apply(parse_input(_ttl(f'<{SEX}1> rdfs:label "Man" .')), "patch")
    index_directory(tmp_path / "kg", db, max_obs_per_file=0)  # full re-index wipes edits
    assert store.get_entity(SEX + "9") is None
    assert store.get_entity(SEX + "1")["label"] == "Male"

    res = admin.replay_changesets()
    assert res["changesets_replayed"] == 2
    assert store.get_entity(SEX + "9")["label"] == "Other"
    assert store.get_entity(SEX + "1")["label"] == "Man"
    # idempotent
    assert admin.replay_changesets()["triples_added"] == 0


def test_sync_replaces_only_one_files_contribution(env) -> None:
    admin, store, _ = env
    # Another file also says something about Sex#1; sync of Sex.ttl must leave it alone.
    admin.apply(parse_input(_ttl(f'<{SEX}1> skos:note "from elsewhere" .')), "merge", source="other")
    new_version = _ttl(
        f'<{SEX}1> a qb4o:LevelMember ; rdfs:label "Man" ; qb4o:memberOf <{SEX_TBOX}Sex> .\n'
        f'<{SEX}3> a qb4o:LevelMember ; rdfs:label "Other" ; qb4o:memberOf <{SEX_TBOX}Sex> .'
    )  # Sex#2 dropped, Sex#1 relabelled, Sex#3 added
    sf = "dimensions/sex/abox/Sex.ttl"

    with pytest.raises(KGAdminError):
        admin.diff(parse_input(new_version), "sync")

    d = admin.diff(parse_input(new_version), "sync", source_file=sf)
    status = {e["iri"]: e["status"] for e in d["entities"]}
    assert status == {SEX + "1": "modified", SEX + "2": "removed", SEX + "3": "new"}

    res = admin.apply(parse_input(new_version), "sync", source_file=sf)
    assert res["changeset"]["source"] == f"admin/sync:{sf}"
    assert store.get_entity(SEX + "2") is None
    assert store.get_entity(SEX + "1")["label"] == "Man"
    raw = admin.get_entity_raw(SEX + "1")
    assert {t["source_file"] for t in raw["triples"]} == {sf, "admin/other"}
    assert {t["source_file"] for t in admin.get_entity_raw(SEX + "3")["triples"]} == {sf}
    # syncing the same version again is a no-op
    assert admin.apply(parse_input(new_version), "sync", source_file=sf)["applied"] is False

    sources = {s["source_file"]: s["triples"] for s in admin.list_sources()}
    assert sources[sf] == 6 and sources["admin/other"] == 1

    admin.revert(res["changeset"]["id"])
    assert store.get_entity(SEX + "2")["label"] == "Female"
    assert store.get_entity(SEX + "3") is None
    assert store.get_entity(SEX + "1")["label"] == "Male"


def test_export_entity_round_trips(env) -> None:
    admin, _, _ = env
    ttl = admin.export_entity(SEX + "1")
    parsed = parse_input(ttl)
    assert admin.diff(parsed, "replace")["summary"]["has_changes"] is False


# --------------------------------------------------------------------------- embeddings + web


@pytest.mark.asyncio
async def test_embed_and_link_into_web(env) -> None:
    admin, store, db = env
    res = await admin.embed_and_link([SEX + "1", SEX + "2", DS + "Gender"], fake_embed)
    assert res["embedded"] == 3 and res["total_vectors"] == 3
    # 'Female' (sex KG) and 'Gender of household head' (demo KG) are close -> bridged both ways
    links = store.get_cross_kg_links(SEX + "2")
    assert any(link["target_iri"] == DS + "Gender" for link in links)
    assert not any(link["target_iri"] == SEX + "1" for link in links)  # same partition never linked

    hits = store.vector_search(fake_vector("female gender"), top_k=3, min_cosine=0.5)
    assert {h[0] for h in hits} >= {SEX + "2", DS + "Gender"}

    # deleting an entity drops its vector and its links
    admin.delete_entity(DS + "Gender")
    res = await admin.embed_and_link([], fake_embed, deleted=[DS + "Gender"])
    assert res["total_vectors"] == 2 and res["links"]["removed"] >= 2
    assert store.get_cross_kg_links(SEX + "2") == []
    assert admin.missing_embeddings() == []


# --------------------------------------------------------------------------- HTTP API


@pytest.fixture()
def client(env):
    admin, _, _ = env
    app = FastAPI()
    app.include_router(build_router(admin, TOKEN, fake_embed))
    with TestClient(app) as c:
        yield c


H = {"Authorization": f"Bearer {TOKEN}"}


def test_api_requires_token(env) -> None:
    admin, _, _ = env
    app = FastAPI()
    app.include_router(build_router(admin, TOKEN, fake_embed))
    disabled = FastAPI()
    disabled.include_router(build_router(admin, "", fake_embed))
    with TestClient(app) as c, TestClient(disabled) as d:
        assert c.get("/api/kg-admin/status").status_code == 401
        assert c.get("/api/kg-admin/status", headers={"Authorization": "Bearer nope"}).status_code == 401
        assert c.get("/api/kg-admin/status", headers={"X-KG-Admin-Token": TOKEN}).status_code == 200
        assert d.get("/api/kg-admin/status", headers=H).status_code == 503


def test_api_full_flow(client: TestClient) -> None:
    body = {"content": _ttl(f'<{SEX}9> a qb4o:LevelMember ; rdfs:label "Third gender" .'), "mode": "merge"}

    v = client.post("/api/kg-admin/validate", json=body, headers=H)
    assert v.status_code == 200 and v.json()["new_subjects"] == 1

    dry = client.post("/api/kg-admin/apply", json={**body, "dry_run": True}, headers=H).json()
    assert dry["applied"] is False and dry["diff"]["summary"]["new_entities"] == 1

    r = client.post(
        "/api/kg-admin/apply",
        json={**body, "source": "api", "wait_for_embedding": True},
        headers=H,
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["applied"] is True
    job = out["embedding_job"]
    assert job["status"] == "done", job
    assert client.get(f"/api/kg-admin/jobs/{job['id']}", headers=H).json()["result"]["embedded"] == 1

    ent = client.get("/api/kg-admin/entity", params={"iri": SEX + "9"}, headers=H).json()
    assert ent["entity"]["label"] == "Third gender" and ent["entity"]["source_file"] == "admin/api"

    up = client.post(
        "/api/kg-admin/entity",
        json={"entity": {"iri": SEX + "9", "label": "Other"}, "embed": False},
        headers=H,
    ).json()
    assert up["diff"]["entities"][0]["label_after"] == "Other"

    exported = client.get("/api/kg-admin/entity/export", params={"iri": SEX + "9"}, headers=H)
    assert exported.status_code == 200 and "Other" in exported.text

    cmp_ = client.post(
        "/api/kg-admin/compare",
        json={"old": {"content": body["content"]}, "new": {"content": exported.text}},
        headers=H,
    ).json()
    assert cmp_["summary"]["modified_entities"] == 1

    cs = client.get("/api/kg-admin/changesets", headers=H).json()
    assert cs["total"] == 2
    rev = client.post(f"/api/kg-admin/changesets/{cs['changesets'][0]['id']}/revert", json={"embed": False}, headers=H)
    assert rev.status_code == 200
    assert client.post(f"/api/kg-admin/changesets/{cs['changesets'][0]['id']}/revert", headers=H).status_code == 409

    d = client.delete("/api/kg-admin/entity", params={"iri": SEX + "9"}, headers=H)
    assert d.status_code == 200 and d.json()["embedding_job"]["status"] == "done"
    assert client.get("/api/kg-admin/entity", params={"iri": SEX + "9"}, headers=H).status_code == 404

    st = client.get("/api/kg-admin/status", headers=H).json()
    assert st["changesets_total"] == 4 and st["embeddings"]["count"] == 0


def test_api_errors(client: TestClient) -> None:
    assert client.post("/api/kg-admin/diff", json={"content": "<a> <b> .", "format": "turtle"}, headers=H).status_code == 422
    assert client.post("/api/kg-admin/diff", json={"content": "x", "mode": "upsert"}, headers=H).status_code == 422
    assert client.get("/api/kg-admin/changesets/nope", headers=H).status_code == 404
    assert client.delete("/api/kg-admin/entity", params={"iri": BASE + "missing"}, headers=H).status_code == 404
    assert client.post("/api/kg-admin/relink", headers=H).status_code == 409  # no embeddings yet


def test_merge_parts_keep_source_file_and_empty_index(tmp_path: Path) -> None:
    from scripts.index_kg import create_empty_index

    db = tmp_path / "empty.db"
    create_empty_index(db)
    with pytest.raises(SystemExit):
        create_empty_index(db)  # never overwrites
    store = KGStore(db, tmp_path / "e.npz")
    admin = KGAdmin(db, tmp_path / "a.db", tmp_path / "e.npz")
    assert store.get_stats()["total_entities"] == 0

    sf = "dimensions/sex/abox/Sex.ttl"
    part1 = _ttl(f'<{SEX}1> a qb4o:LevelMember ; rdfs:label "Male" .')
    part2 = _ttl(f'<{SEX}2> a qb4o:LevelMember ; rdfs:label "Female" .')
    for part in (part1, part2):
        admin.apply(parse_input(part), "merge", source_file=sf)
    assert {s["source_file"] for s in admin.list_sources()} == {sf}
    assert store.get_entity(SEX + "2")["label"] == "Female"
    assert store.get_stats()["total_entities"] == 2
    assert store.get_stats()["files_indexed"] == 1  # two parts, one file
    # the parts together now behave like the whole file: syncing it is a no-op
    whole = _ttl(f'<{SEX}1> a qb4o:LevelMember ; rdfs:label "Male" .\n<{SEX}2> a qb4o:LevelMember ; rdfs:label "Female" .')
    assert admin.diff(parse_input(whole), "sync", source_file=sf)["summary"]["has_changes"] is False


def test_search_matches_words_in_any_script(env) -> None:
    from app.kg_store import sanitize_fts_query

    assert sanitize_fts_query("মোবাইল ব্রডব্যান্ড") == '"মোবাইল"* AND "ব্রডব্যান্ড"*'
    assert sanitize_fts_query("a:b/c#d-e_f") == '"a"* AND "b"* AND "c"* AND "d"* AND "e_f"*'


def test_missing_embeddings_skips_fine_grained_geography(env) -> None:
    admin, _, _ = env
    admin.apply(
        parse_input(_ttl(f'<{BASE}dimensions/geography/abox/ADM5#1> a qb4o:LevelMember ; rdfs:label "Ward 1" .')),
        "merge",
        source_file="dimensions/geography/abox/ADM5.ttl",
    )
    missing = admin.missing_embeddings()
    assert BASE + "dimensions/geography/abox/ADM5#1" not in missing
    assert SEX + "1" in missing


def test_change_log_readable_while_a_write_is_open(env) -> None:
    import sqlite3

    admin, _, _ = env
    conn = admin._write_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO adm.kg_changesets (id, created_at, mode, source) VALUES ('pending', 'now', 'merge', 'x')"
        )
        # a reader must not hit "database is locked" while the write transaction is open
        assert admin.list_changesets()["total"] == 0  # sees the last committed state, not the open write
    finally:
        conn.execute("ROLLBACK")
        conn.close()
    assert sqlite3.connect(admin.admin_db_path).execute("PRAGMA journal_mode").fetchone()[0] == "wal"
