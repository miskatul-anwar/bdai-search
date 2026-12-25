"""Analytics engine and AI wiring, on a small hand-checked KG."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app import analytics
from app import main as app_main
from app.analytics import AnalyticsEngine, AnalyticsError, AnalyticsPlan
from app.observations import create_schema, load_dataset

KG = "https://example.org/kg"
GEO = f"{KG}/dimensions/geography"
RES = f"{KG}/dimensions/residence"
ELE = f"{KG}/dimensions/electricity"
SOC = f"{KG}/datasets/socioeconomic"
DATASET = "HouseByElectricity"

# (mouza code, residence, households)
OBSERVATIONS = [
    ("10010101", "1", 100),
    ("10010102", "2", 50),
    ("10020101", "1", 30),
    ("20030101", "1", 7),  # district 2003 exists, but this mouza has no geography entry
    ("20040101", None, 400),  # no residence recorded
]


def _build(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE entities (iri TEXT PRIMARY KEY, kind TEXT)")
    conn.execute("CREATE TABLE triples (subject TEXT, predicate TEXT, object TEXT, is_literal INTEGER)")

    def entity(iri: str, kind: str, *triples: tuple[str, str, int]) -> None:
        conn.execute("INSERT INTO entities VALUES (?, ?)", (iri, kind))
        conn.executemany("INSERT INTO triples VALUES (?, ?, ?, ?)", [(iri, *t) for t in triples])

    def member(dim: str, level: str, code: str, name: str | None, parent: tuple[str, str] | None = None) -> None:
        triples = [(analytics.QB4O_MEMBER_OF, f"{dim}/tbox#{level}", 0)]
        if name:
            triples.append((f"{dim}/tbox#unitName", name, 1))
        if parent:
            triples.append((f"{dim}/tbox#in{parent[0]}", f"{dim}/abox/{parent[0]}#{parent[1]}", 0))
        entity(f"{dim}/abox/{level}#{code}", "LevelMember", *triples)

    member(GEO, "ADM1", "10", "BARISAL")
    member(GEO, "ADM1", "20", "CHITTAGONG DIVISION")
    for code, name in [("1001", "Barguna"), ("1002", "Bhola"), ("2003", "Bandarban"), ("2004", "Comilla")]:
        member(GEO, "ADM2", code, name, ("ADM1", code[:2]))
    member(GEO, "ADM5", "10010101", "Kotwali", ("ADM2", "1001"))
    member(GEO, "ADM5", "10010102", "Amtali", ("ADM2", "1001"))
    member(GEO, "ADM5", "10020101", "Kotwali", ("ADM2", "1002"))
    member(GEO, "ADM5", "20040101", "Laksam", ("ADM2", "2004"))
    member(RES, "Residence", "1", "Rural")
    member(RES, "Residence", "2", "Urban")
    member(ELE, "Electricity", "154", None)

    measure = f"{SOC}/tbox#households"
    entity(measure, "Entity", (analytics.RDF_TYPE, analytics.QB_MEASURE, 0), (analytics.RDFS_LABEL, "Households", 1))
    entity(f"{SOC}/tbox#{DATASET}", "Dataset")
    entity(f"{SOC}/tbox#HouseByToilet", "Dataset")
    for code, residence, value in OBSERVATIONS:
        triples = [
            (analytics.QB_DATASET, f"{SOC}/tbox#{DATASET}", 0),
            (f"{GEO}/tbox#ADM5", f"{GEO}/abox/ADM5#{code}", 0),
            (f"{ELE}/tbox#Electricity", f"{ELE}/abox/Electricity#154", 0),
            (measure, str(value), 1),
        ]
        if residence:
            triples.append((f"{RES}/tbox#Residence", f"{RES}/abox/Residence#{residence}", 0))
        entity(f"{SOC}/abox/{DATASET}#{code}", "Observation", *triples)
    conn.commit()
    conn.close()


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    path = tmp_path / "kg.db"
    _build(path)
    return path


def build_store(db: Path, out: Path) -> Path:
    """Move the records of `db` into a compact store, as scripts/index_observations.py would."""
    conn = sqlite3.connect(db)
    records = [
        (iri, conn.execute("SELECT predicate, object, is_literal FROM triples WHERE subject = ?", (iri,)).fetchall())
        for (iri,) in conn.execute("SELECT iri FROM entities WHERE kind = 'Observation'").fetchall()
    ]
    conn.execute("DELETE FROM triples WHERE subject IN (SELECT iri FROM entities WHERE kind = 'Observation')")
    conn.execute("DELETE FROM entities WHERE kind = 'Observation'")
    conn.commit()
    conn.close()
    store = sqlite3.connect(out)
    create_schema(store)
    load_dataset(store, records, {f"{SOC}/tbox#households"}, "datasets/x.ttl")
    store.commit()
    store.close()
    return out


@pytest.fixture(params=["index", "store"])
def engine(request: pytest.FixtureRequest, db: Path, tmp_path: Path) -> AnalyticsEngine:
    """Every calculation must come out the same from the main index and from the compact store."""
    if request.param == "index":
        return AnalyticsEngine(db)
    return AnalyticsEngine(db, build_store(db, tmp_path / "observations.db"))


def _plan(**kw) -> AnalyticsPlan:
    return AnalyticsPlan.model_validate({"dataset": DATASET, **kw})


def _table(result: dict) -> list[tuple]:
    return [(*r["group"].values(), r["value"]) for r in result["rows"]]


def test_catalog_lists_rolled_up_levels_and_empty_datasets(engine: AnalyticsEngine) -> None:
    cat = engine.catalog()
    (ds,) = cat["datasets"]
    assert (ds["dataset"], ds["records"]) == (DATASET, 5)
    assert {lv["level"]: lv["members"] for lv in ds["levels"]} == {
        "ADM1": 2, "ADM2": 4, "ADM5": 5, "Electricity": 1, "Residence": 2,
    }
    assert cat["datasets_without_records"] == ["HouseByToilet"]


def test_totals_ranking_and_share(engine: AnalyticsEngine) -> None:
    total = engine.run(_plan())
    assert (total["overall"], total["records"], total["rows"]) == (587, 5, [])

    res = engine.run(_plan(group_by=["ADM2"], limit=2))
    assert _table(res) == [("Comilla", 400), ("Barguna", 150)]
    assert res["groups_total"] == 4
    assert res["rows"][0]["share_pct"] == 68.1


def test_unit_missing_from_geography_is_placed_by_code_and_disclosed(engine: AnalyticsEngine) -> None:
    res = engine.run(_plan(group_by=["ADM2"], order="asc", limit=1))
    assert _table(res) == [("Bandarban", 7)]
    assert any("1 records belong to areas with gaps" in n for n in res["notes"])
    # Not climbing the hierarchy, so there is nothing to disclose.
    assert not any("area code" in n for n in engine.run(_plan(group_by=["Residence"]))["notes"])


def test_two_way_grouping_and_records_without_a_group(engine: AnalyticsEngine) -> None:
    res = engine.run(_plan(group_by=["ADM1", "Residence"]))
    assert _table(res) == [
        ("BARISAL", "Rural", 130),
        ("BARISAL", "Urban", 50),
        ("CHITTAGONG DIVISION", "Rural", 7),
    ]
    assert any("1 records (households: 400)" in n for n in res["notes"])


def test_average_and_count(engine: AnalyticsEngine) -> None:
    assert engine.run(_plan(aggregate="avg"))["overall"] == 117.4
    assert _table(engine.run(_plan(aggregate="count", group_by=["Residence"]))) == [("Rural", 3), ("Urban", 1)]


@pytest.mark.parametrize("name", ["Chittagong", "chattogram", "Chattogram Division", "20"])
def test_filter_accepts_spelling_variants_and_codes(engine: AnalyticsEngine, name: str) -> None:
    assert engine.run(_plan(filters=[{"level": "ADM1", "values": [name]}]))["overall"] == 407


def test_unknown_and_ambiguous_places_are_refused(engine: AnalyticsEngine) -> None:
    with pytest.raises(AnalyticsError, match="Did you mean Barguna"):
        engine.run(_plan(filters=[{"level": "ADM2", "values": ["Bargona"]}]))
    with pytest.raises(AnalyticsError, match=r"Kotwali \(Barguna\); Kotwali \(Bhola\)"):
        engine.run(_plan(filters=[{"level": "ADM5", "values": ["Kotwali"]}]))
    narrowed = engine.run(
        _plan(filters=[{"level": "ADM5", "values": ["Kotwali"]}, {"level": "ADM2", "values": ["Bhola"]}])
    )
    assert narrowed["overall"] == 30


def test_same_named_units_are_distinguished(engine: AnalyticsEngine) -> None:
    names = {r["group"]["ADM5"] for r in engine.run(_plan(group_by=["ADM5"]))["rows"]}
    assert {"Kotwali (Barguna)", "Kotwali (Bhola)", "Amtali"} <= names


def test_single_category_is_flagged_as_not_a_rate(engine: AnalyticsEngine) -> None:
    assert any("code 154" in n and "not a rate" in n for n in engine.run(_plan())["notes"])


@pytest.mark.parametrize(
    ("plan", "message"),
    [
        ({"dataset": "HouseByToilet"}, "haven't been loaded"),
        ({"dataset": "x'; DROP TABLE triples; --"}, "no dataset"),
        ({"dataset": DATASET, "group_by": ["Year"]}, "no level"),
        ({"dataset": DATASET, "measure": "income"}, "no measure"),
    ],
)
def test_plans_outside_the_catalog_are_refused(engine: AnalyticsEngine, plan: dict, message: str) -> None:
    with pytest.raises(AnalyticsError, match=message):
        engine.run(AnalyticsPlan.model_validate(plan))


def test_reloads_when_the_database_changes(db: Path) -> None:
    engine = AnalyticsEngine(db)
    assert engine.run(_plan())["overall"] == 587
    conn = sqlite3.connect(db)
    conn.execute("UPDATE triples SET object = '1007' WHERE object = '7'")
    conn.commit()
    conn.close()
    assert engine.run(_plan())["overall"] == 1587


def test_number_check_rejects_invented_figures(engine: AnalyticsEngine) -> None:
    res = engine.run(_plan(group_by=["ADM2"]))
    ok = "Comilla has the most, 400 households, 68.1% of the 587 total."
    assert analytics.numbers_are_grounded(ok, res, "Which district has the most?")
    assert not analytics.numbers_are_grounded("Comilla has 401 households.", res, "Which district?")
    assert not analytics.numbers_are_grounded("This will reach 650 by 2030.", res, "Which district?")


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Which district has the most households with electricity?", True),
        ("Compare Dhaka and Khulna", True),
        ("What will it be in 2030?", True),
        ("কোন জেলায় সবচেয়ে বেশি?", True),
        ("What is ADM1?", False),
        ("Toilet facility dataset", False),
    ],
)
def test_gate(question: str, expected: bool) -> None:
    assert analytics.looks_analytical(question) is expected


# --- endpoints ---


@pytest.fixture()
def client(engine: AnalyticsEngine):
    with (
        patch.object(app_main, "analytics_engine", engine),
        patch.object(app_main.tunnel, "start", return_value=False),
        patch.object(app_main.tunnel, "stop", return_value=None),
        patch.object(app_main.ollama, "unload", new=AsyncMock(return_value={"unloaded": False})),
        patch.object(app_main.ollama, "embed_query", new=AsyncMock(return_value=None)),
        TestClient(app_main.app) as c,
    ):
        yield c


def _ai(plan, explanation="unused"):
    plan_mock = AsyncMock(side_effect=plan) if isinstance(plan, Exception) else AsyncMock(return_value=plan)
    return (
        patch.object(app_main.ollama, "plan_analytics", new=plan_mock),
        patch.object(app_main.ollama, "explain_analytics", new=AsyncMock(return_value=explanation)),
    )


RANK = {"intent": "compute", "dataset": DATASET, "measure": None, "group_by": ["ADM2"], "limit": 2}


def test_direct_query_endpoint(client: TestClient) -> None:
    assert client.get("/api/analytics/catalog").json()["datasets"][0]["dataset"] == DATASET
    r = client.post("/api/analytics/query", json={"dataset": DATASET, "group_by": ["ADM1"]})
    assert r.status_code == 200 and r.json()["rows"][0]["value"] == 407
    assert client.post("/api/analytics/query", json={"dataset": "nope"}).status_code == 422
    assert client.post("/api/analytics/query", json={"dataset": DATASET, "limit": 9999}).status_code == 422


def test_overview_returns_computed_answer(client: TestClient) -> None:
    plan, explain = _ai(RANK, "Comilla has the most, with 400 households.")
    with plan, explain:
        body = client.post("/api/ai/overview", json={"query": "Which district has the most households?"}).json()
    assert body["text"].startswith("Comilla has the most, with 400 households.")
    assert "| 1 | Comilla | 400 | 68.1% |" in body["text"]
    assert "not a rate" in body["text"]
    assert body["analytics"]["rows"][0]["value"] == 400
    assert body["citations"][0]["kind"] == "Dataset"


def test_invented_figures_are_replaced(client: TestClient) -> None:
    plan, explain = _ai(RANK, "Comilla has 999,999 households.")
    with plan, explain:
        body = client.post("/api/ai/overview", json={"query": "Which district has the most households?"}).json()
    assert "999" not in body["text"]
    assert "Highest: **Comilla** with 400." in body["text"]


def test_forecast_is_declined_without_figures(client: TestClient) -> None:
    plan, explain = _ai({"intent": "unsupported", "reason": "forecast"})
    with plan, explain:
        body = client.post(
            "/api/ai/followup", json={"messages": [{"role": "user", "content": "What will it be in 2030?"}]}
        ).json()
    assert body["answer"].startswith("I can't predict that")
    assert body["analytics"] is None


@pytest.mark.parametrize(
    "plan", [{"intent": "lookup"}, {"intent": "compute"}, {"intent": "compute", "dataset": 5}, RuntimeError("down")]
)
def test_unusable_plans_fall_back_to_search(client: TestClient, plan) -> None:
    normal = {"query": "q", "model": "m", "text": "from search", "citations": [], "follow_ups": []}
    p, e = _ai(plan)
    with p, e, patch.object(app_main.ollama, "generate_overview", new=AsyncMock(return_value=normal)):
        body = client.post("/api/ai/overview", json={"query": "How many districts are there?"}).json()
    assert body["text"] == "from search"


def test_short_followup_keeps_analytical_context(client: TestClient) -> None:
    plan, explain = _ai(RANK, "Comilla leads.")
    messages = [
        {"role": "user", "content": "Which district has the most households?"},
        {"role": "assistant", "content": "Comilla."},
        {"role": "user", "content": "And in Barisal?"},
    ]
    with plan as plan_mock, explain:
        r = client.post("/api/ai/followup", json={"messages": messages})
    assert r.status_code == 200
    assert plan_mock.call_args.args[0] == ["Which district has the most households?", "And in Barisal?"]


def test_sentence_labels_are_shortened_to_a_name() -> None:
    found = analytics._Definitions(measures={"x#a": "It represents the number of people that are literate", "x#b": "Number of Household"})
    names = [analytics.figure_name(found, p) for p in ("x#a", "x#b", "x#numberOfThings")]
    assert names == ["Number of people that are literate", "Number of Household", "numberOfThings"]
