"""The compact record store: loading, record pages, area figures and the catalog given to the model."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

import pytest

from app.analytics import AnalyticsEngine, AnalyticsError, AnalyticsPlan, compact_catalog
from app.kg_store import KGStore
from app.observations import (
    QB_DATASET,
    QB_OBSERVATION,
    RDF_TYPE,
    ObservationError,
    ObservationStore,
    create_schema,
    load_dataset,
)
from scripts.index_kg import create_empty_index
from tests.test_analytics import DATASET, GEO, RES, SOC, _build, build_store

HOUSES = f"{SOC}/tbox#households"
SEX = f"{SOC}/tbox#PopBySex"


def record(name: str, area: str, category: str, value: str, dataset: str = SEX, **extra: str):
    triples = [
        (RDF_TYPE, QB_OBSERVATION, 0),
        (QB_DATASET, dataset, 0),
        (f"{GEO}/tbox#ADM5", f"{GEO}/abox/ADM5#{area}", 0),
        (f"{RES}/tbox#Residence", f"{RES}/abox/Residence#{category}", 0),
        (HOUSES, value, 1),
        *((f"{SOC}/tbox#{k}", v, 1) for k, v in extra.items()),
    ]
    return f"{SOC}/abox/PopBySex#{name}", triples


def load(path: Path, records, source: str = "datasets/s.ttl"):
    conn = sqlite3.connect(path)
    create_schema(conn)
    report = load_dataset(conn, records, {HOUSES}, source)
    conn.commit()
    conn.close()
    return report


RECORDS = [
    record("10010101_1", "10010101", "1", "10"),
    record("10010101_2", "10010101", "2", "2.5"),
    record("007_1", "007", "1", "3"),  # leading zeros must survive
    record("odd-name", "10010102", "1", "4"),
    record("10010102_2", "10010102", "2", "n/a", note="hello"),
]


def test_records_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "o.db"
    report = load(path, RECORDS)
    assert (report.records, report.without_figure, report.repeated) == (5, 1, 0)
    assert report.ignored == {"households": 1, "note": 1}
    store = ObservationStore(path)
    for iri, triples in RECORDS[:4]:
        source, found = store.record(iri)
        assert source == "datasets/s.ttl"
        assert set(found) == set(triples)
    for missing in ("10010101_3", "7_1", "x", "10010102_1"):
        assert store.record(f"{SOC}/abox/PopBySex#{missing}") is None
    assert ObservationStore(tmp_path / "none.db").record(RECORDS[0][0]) is None


def test_references_cover_every_dataset(tmp_path: Path) -> None:
    path = tmp_path / "o.db"
    load(path, RECORDS)
    other = [(iri.replace("PopBySex", "Other"), t) for iri, t in (record(f"{i}_1", str(i), "1", "1", f"{SOC}/tbox#Other") for i in range(50))]
    load(path, other)
    store = ObservationStore(path)
    rural = store.references(f"{RES}/abox/Residence#1", 6)
    assert len(rural) == 6 and {r[0].split("#")[0].rsplit("/", 1)[1] for r in rural} == {"PopBySex", "Other"}
    assert {r[0] for r in store.references(f"{GEO}/abox/ADM5#10010102", 10)} == {
        f"{SOC}/abox/PopBySex#odd-name", f"{SOC}/abox/PopBySex#10010102_2",
    }
    assert len(store.references(SEX, 3)) == 3
    assert store.references(f"{GEO}/abox/ADM5#nowhere", 3) == []


def test_repeats_and_reloading_do_not_double_count(tmp_path: Path) -> None:
    path = tmp_path / "o.db"
    assert load(path, [*RECORDS, RECORDS[0], RECORDS[3]]).repeated == 2
    assert load(path, RECORDS).records == 5
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM datasets").fetchone() == (1,)


def test_mixed_datasets_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ObservationError, match="belongs to"):
        load(tmp_path / "o.db", [RECORDS[0], record("1_1", "1", "1", "1", f"{SOC}/tbox#Other")])


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    path = tmp_path / "kg.db"
    _build(path)
    return path


def test_definitions_are_saved_until_the_index_changes(db: Path, tmp_path: Path, monkeypatch) -> None:
    store = build_store(db, tmp_path / "o.db")
    AnalyticsEngine(db, store).ensure_loaded()
    scans = []
    scan = AnalyticsEngine._scan_index
    monkeypatch.setattr(AnalyticsEngine, "_scan_index", lambda self, *a: scans.append(1) or scan(self, *a))
    engine = AnalyticsEngine(db, store)
    engine.ensure_loaded()
    engine.ensure_loaded()
    assert not scans
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE triples SET object = 'Barguna Sadar' WHERE object = 'Barguna'")
    plan = AnalyticsPlan(dataset=DATASET, group_by=["ADM2"])
    assert "Barguna Sadar" in {r["group"]["ADM2"] for r in engine.run(plan)["rows"]}
    assert len(scans) == 1


def test_store_and_index_datasets_work_side_by_side(db: Path, tmp_path: Path) -> None:
    store = tmp_path / "o.db"
    load(store, RECORDS)
    engine = AnalyticsEngine(db, store)  # DATASET is only in the index, PopBySex only in the store
    assert engine.run(AnalyticsPlan(dataset=DATASET))["overall"] == 587
    assert engine.run(AnalyticsPlan(dataset="PopBySex"))["overall"] == 19.5
    load(store, RECORDS[:1])
    assert engine.run(AnalyticsPlan(dataset="PopBySex"))["overall"] == 10


def test_area_figures_come_from_every_dataset(db: Path, tmp_path: Path) -> None:
    store = build_store(db, tmp_path / "o.db")
    load(store, RECORDS)
    engine = AnalyticsEngine(db, store)
    houses, sex = engine.figures(f"{GEO}/abox/ADM2#1001")
    assert (houses["measures"][0]["total"], sex["measures"][0]["total"]) == (150, 16.5)
    split = next(s for s in houses["splits"] if s["level"] == "Residence")
    assert [(r["name"], r["values"]) for r in split["rows"]] == [("Rural", [100]), ("Urban", [50])]
    comilla = engine.figures(f"{GEO}/abox/ADM2#2004")[0]
    assert next(s for s in comilla["splits"] if s["level"] == "Residence")["rows"][0]["name"] == "not stated"
    assert engine.figures(f"{SOC}/tbox#{DATASET}") == []


def test_record_and_area_pages(tmp_path: Path) -> None:
    index, path = tmp_path / "kg.db", tmp_path / "o.db"
    create_empty_index(index)
    load(path, RECORDS)
    store = KGStore(index, None, path)
    page = store.get_entity(RECORDS[0][0])
    assert (page["kind"], page["source_file"], len(page["outgoing"])) == ("Observation", "datasets/s.ttl", 5)
    area = store.get_entity(f"{GEO}/abox/ADM5#10010101")
    assert [(r["subject_kind"], r["predicate_label"]) for r in area["incoming"]] == [("Observation", "ADM5")] * 2
    assert store.get_entity(f"{SOC}/abox/PopBySex#nope") is None
    assert KGStore(index, None).get_entity(RECORDS[0][0]) is None


def test_compact_catalog_describes_shared_levels_once() -> None:
    districts = [f"District {i}" for i in range(64)]
    datasets = [
        {
            "dataset": f"D{i}",
            "records": 1,
            "measures": [{"measure": "n", "meaning": "Number"}],
            "levels": [
                {"level": "ADM2", "meaning": "district", "members": 64, "values": districts},
                {"level": "ADM5", "meaning": "mouza", "members": 60000 + i},
                {"level": f"Topic{i}", "meaning": "topic", "members": 1, "values": [f"value {i}"]},
            ],
        }
        for i in range(15)
    ]
    small = compact_catalog({"datasets": datasets, "datasets_without_records": ["Empty"]})
    assert small["levels"]["ADM2"] == {"meaning": "district", "values": sorted(districts)}
    assert small["levels"]["ADM5"] == {"meaning": "mouza", "members": 60014}
    assert small["datasets"][3] == {"dataset": "D3", "measures": {"n": "Number"}, "levels": ["ADM2", "ADM5", "Topic3"]}
    assert small["datasets_without_records"] == ["Empty"]
    assert json.dumps(small).count("District 7\"") == 1


def test_several_values_for_one_figure(tmp_path: Path) -> None:
    def several(area: str, *found: str):
        iri, triples = record(f"{area}_1", area, "1", found[0])
        return iri, triples + [(HOUSES, value, 1) for value in found[1:]]

    # Parts merged with their total, wherever it stands; the previous group's value before the record's own.
    records = [several("1", "853", "2203", "3056"), several("2", "5", "9", "4"), several("3", "160", "122"), several("4", "7")]
    conn = sqlite3.connect(tmp_path / "s.db")
    create_schema(conn)
    report = load_dataset(conn, records, {HOUSES}, "x.ttl")
    dataset, position = conn.execute("SELECT dataset_id, position FROM dataset_columns WHERE is_measure").fetchone()
    stored = conn.execute(f"SELECT c{position} FROM obs_{dataset}").fetchall()
    assert sorted(v for (v,) in stored) == [7, 9, 122, 3056]
    assert report.several_values == 3
    conn.close()


def test_miscoded_districts_are_corrected(tmp_path: Path) -> None:
    livpos, literacy = f"{SOC}/tbox#PopByAdm5ResLivpos", f"{SOC}/tbox#PopByAdm5ResSexLiteracy"
    path = tmp_path / "o.db"
    kept = record("26010101_1", "26010101", "1", "10", livpos)
    report = load(path, [kept, record("30360101_1", "30360101", "1", "5", livpos)])
    assert (report.records, report.moved, report.moved_twice) == (2, 1, 0)
    store = ObservationStore(path)
    assert set(store.record(kept[0])[1]) == set(kept[1])
    _, found = store.record(f"{SOC}/abox/PopBySex#30360101_1")  # still under its published name
    assert (f"{GEO}/tbox#ADM5", f"{GEO}/abox/ADM5#60360101", 0) in found

    right, wrong = record("55520101_1", "55520101", "1", "7", literacy), record("30520101_1", "30520101", "1", "7", literacy)
    only_wrong = record("30520102_1", "30520102", "1", "3", literacy)
    for records in ([right, wrong, only_wrong], [only_wrong, wrong, right]):
        report = load(path, records)
        assert (report.records, report.moved, report.moved_twice) == (2, 1, 1)
        assert store.record(right[0]) and store.record(only_wrong[0]) and not store.record(wrong[0])
    with pytest.raises(ObservationError, match="differ"):
        load(tmp_path / "refused.db", [right, record("30520101_1", "30520101", "1", "8", literacy)])
    # The same codes are left alone in other datasets.
    assert load(path, [record("30360101_1", "30360101", "1", "5")]).moved == 0


def test_a_total_repeated_for_every_category_is_not_added_up(db: Path, tmp_path: Path) -> None:
    literate = f"{SOC}/tbox#literate"
    records = []
    for i in range(1, 121):
        for category in ("1", "2"):
            iri, triples = record(f"{i}_{category}", str(i), category, str(100 + i))
            records.append((iri, [*triples, (literate, str(i * int(category)), 1)]))
    store = tmp_path / "o.db"
    conn = sqlite3.connect(store)
    create_schema(conn)
    report = load_dataset(conn, records, {HOUSES, literate}, "x.ttl")
    conn.commit()
    conn.close()
    assert report.repeats == {"households": "Residence"}
    engine = AnalyticsEngine(db, store)
    entry = next(d for d in engine.catalog()["datasets"] if d["dataset"] == "PopBySex")
    assert [m["measure"] for m in entry["measures"]] == ["literate"]
    assert engine.run(AnalyticsPlan(dataset="PopBySex"))["overall"] == 3 * 120 * 121 / 2
    with pytest.raises(AnalyticsError, match="same total for every residence.*Available: literate"):
        engine.run(AnalyticsPlan(dataset="PopBySex", measure="households"))
    # The record itself still shows it.
    assert (HOUSES, "101", 1) in ObservationStore(store).record(records[0][0])[1]


def test_waits_for_another_process_writing_to_the_store(db: Path, tmp_path: Path) -> None:
    store = build_store(db, tmp_path / "o.db")
    writer = sqlite3.connect(store, check_same_thread=False)
    writer.execute("BEGIN EXCLUSIVE")
    release = threading.Timer(6, writer.rollback)  # longer than SQLite's default wait of 5 s
    release.start()
    assert AnalyticsEngine(db, store).run(AnalyticsPlan(dataset=DATASET))["overall"] == 587
    release.join()
    writer.close()
