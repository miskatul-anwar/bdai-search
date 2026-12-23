"""Raw files -> KG -> index -> vectors -> search, on small but awkward inputs."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
from pathlib import Path

import httpx
import numpy as np
import pyogrio
import pytest
import shapely
from docx import Document
from PIL import Image, ImageDraw
from pyproj import Transformer
from qdrant_client import QdrantClient
from rdflib import Graph, Literal
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Table, TableStyle

from app.kg_admin import KGAdmin, compute_entity_row
from app.kg_store import KGStore
from app.passage_index import PassageIndex
from ingest.build import MANIFEST, BuildError, build
from ingest.documents import _LEGACY_BANGLA_FONT, chunk
from ingest.graph import _term, slug
from scripts.embed_kg import load_entities
from scripts.embed_passages import sync
from scripts.index_kg import (
    PASSAGE_TEXT,
    SOURCE_IRI_BASE,
    index_directory,
    iter_turtle_blocks,
)

PUBLIC = "https://bdai.bike-csecu.com/knowledgegraph/"
GEO_DIR = "dimensions/geography/abox/"
DISTRICTS = {"2015": "CHITTAGONG", "3026": "DHAKA", "6091": "SYLHET"}
UPAZILAS = {"1": ("KALIGANJ", "3026"), "2": ("KALIGANJ", "6091"), "3": ("SAVAR", "3026")}

CONFIG = """
name = "river-health"
title = "River health"

[[tables]]
name = "Households"
path = "households.csv"
title = "Households by district and year"
[tables.dimensions.district]
column = "District"
members = "dimensions/geography/abox/ADM2"
aliases = { Chattogram = "Chittagong", "সিলেট" = "Sylhet" }
[tables.dimensions.upazila]
column = "Upazila"
members = "dimensions/geography/abox/ADM3"
parent = "district"
[tables.dimensions.year]
column = "Year"
[tables.measures.households]
column = "Households"
unit = "households"

[[tables]]
name = "Stations"
url_env = "TEST_STATIONS_URL"
table = "stations"
mode = "entities"
class = "Station"
key = "id"
label = "name"
properties = { river = "river" }
[tables.links.district]
property = "in district"
members = "dimensions/geography/abox/ADM2"
[tables.references.parent_id]
property = "upstream station"
class = "Station"

[[maps]]
name = "Zones"
path = "zones.shp"
class = "Flood zone"
label = "NAME"
key = "ID"
boundary = true

[[maps]]
name = "Gauges"
path = "gauges.geojson"
class = "Gauge"
label = "name"

[[maps]]
name = "Unknown"
path = "noprj.shp"
class = "Mystery"
label = "NAME"

[[images]]
path = "photos/*"

[[documents]]
path = "docs/*"

[mentions]
members = ["dimensions/geography/abox/ADM2", "dimensions/geography/abox/ADM3"]

[claims.relations]
"supplies water to" = "The first place supplies water to the second"
"""


class FakeVision:
    model = "fake-vision"

    def ocr(self, image: bytes) -> str:
        return "Scanned notice: the embankment at Savar was breached."

    def describe(self, image: bytes) -> str:
        return "A flooded road beside a river."


def fake_ask(prompt: str) -> str:
    if "Dhaka supplies water to Savar" not in prompt.replace("\n", " "):
        return '{"claims": []}'
    good = {"subject": "dhaka", "relation": "supplies water to", "object": "savar", "quote": "Dhaka supplies water to Savar."}
    invented = {**good, "quote": "Savar supplies water to Dhaka every day."}
    unknown = {**good, "object": "sylhet"}
    return json.dumps({"claims": [good, invented, unknown]})


def fake_embed(texts: list[str]) -> list[list[float]]:
    """Meaning by keyword: 'breach' and 'dyke failure' point the same way."""
    out = []
    for text in texts:
        seed = int(hashlib.sha1(text.encode()).hexdigest()[:8], 16)
        v = np.random.default_rng(seed).normal(0, 0.02, 16)
        v[0 if ("breach" in text or "dyke" in text) else 1] += 1
        out.append(v.tolist())
    return out


def _members(level: str, rows: dict[str, tuple[str, str | None]]) -> str:
    out = ["@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .", "@prefix qb4o: <http://purl.org/qb4olap/cubes#> ."]
    base = SOURCE_IRI_BASE + GEO_DIR
    for key, (label, parent) in rows.items():
        up = f" ; <{SOURCE_IRI_BASE}dimensions/geography/tbox#inADM2> <{base}ADM2#{parent}>" if parent else ""
        out.append(f'<{base}{level}#{key}> a qb4o:LevelMember ; rdfs:label "{label}" ; '
                   f"qb4o:memberOf <{SOURCE_IRI_BASE}dimensions/geography/tbox#{level}>{up} .")
    return "\n".join(out) + "\n"


def _raw_files(root: Path) -> None:
    (root / "photos").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "households.csv").write_text(
        "District,Upazila,Year,Households\n"
        'Dhaka,Kaliganj,2021,"1,200"\n'
        "সিলেট,Kaliganj,2021,900\n"
        "Dhaka,Savar,2021,n/a\n"
        "Dhaka,Savar,2022,50\n"
        "Dhaka,Savar,2022,51\n"
        "Dhakka,Savar,2022,5\n",
        encoding="utf-8-sig",
    )
    conn = sqlite3.connect(root / "stations.db")
    conn.execute("CREATE TABLE stations (id INTEGER, name TEXT, river TEXT, district TEXT, parent_id INTEGER)")
    conn.executemany("INSERT INTO stations VALUES (?,?,?,?,?)",
                     [(1, "Mirpur", "Turag", "Dhaka", None), (2, "Tongi", "Turag", "Dhaka", 1), (3, "Amin's \"Ghat\"", "", "Nowhere", 99)])
    conn.commit()
    conn.close()

    to_utm = Transformer.from_crs("OGC:CRS84", "EPSG:32646", always_xy=True).transform
    zone = shapely.transform(shapely.box(90.0, 23.5, 90.6, 24.0), lambda x, y: to_utm(x, y), interleaved=False)
    for name, crs in (("zones", "EPSG:32646"), ("noprj", None)):
        pyogrio.raw.write(root / f"{name}.shp", np.array([zone.wkb], dtype=object),
                          [np.array(["Dhaka basin"], dtype=object), np.array([7])], ["NAME", "ID"],
                          geometry_type="Polygon", crs=crs, driver="ESRI Shapefile")
    points = [("Inside gauge", 90.3, 23.8), ("Outside gauge", 92.0, 24.9)]
    (root / "gauges.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"name": n}, "geometry": {"type": "Point", "coordinates": [x, y]}} for n, x, y in points
    ]}))

    exif = Image.Exif()
    exif.get_ifd(0x8825).update({1: "N", 2: (23.0, 48.0, 0.0), 3: "E", 4: (90.0, 18.0, 0.0)})
    exif.get_ifd(0x8769)[0x9003] = "2024:07:01 10:30:00"
    photo = Image.new("RGB", (80, 60), "blue")
    photo.save(root / "photos" / "road_1.jpg", exif=exif)
    (root / "photos" / "zcopy.jpg").write_bytes((root / "photos" / "road_1.jpg").read_bytes())
    (root / "photos" / "broken.jpg").write_bytes(b"not a picture")

    pdf = Canvas(str(root / "docs" / "report.pdf"), pagesize=(595, 842))
    pdf.drawString(60, 780, "Dhaka supplies water to Savar. Kaliganj was not surveyed in this round.")
    table = Table([["Site", "Depth (m)"], ["North pier", "4.2"]])
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 1, "black")]))
    table.wrapOn(pdf, 300, 200)
    table.drawOn(pdf, 60, 650)
    pdf.drawImage(ImageReader(photo), 60, 400, 240, 180)
    pdf.drawString(60, 380, "Figure 1: Turag river in July")
    pdf.showPage()
    scan = Image.new("RGB", (600, 800), "white")
    ImageDraw.Draw(scan).text((50, 50), "notice", fill="black")
    pdf.drawImage(ImageReader(scan), 0, 0, 595, 842)
    pdf.showPage()
    pdf.save()
    (root / "docs" / "broken.pdf").write_bytes(b"%PDF-1.4 rubbish")
    (root / "docs" / "note.txt").write_text("সিলেট জেলায় বন্যা হয়েছে। It's '''odd''' \"\"\"text\"\"\" # with [marks] \\ and a dot.\n\nEnds.", encoding="utf-8")
    doc = Document()
    doc.add_paragraph("Pump inventory for 2023.")
    word_table = doc.add_table(1, 2)
    word_table.rows[0].cells[0].text, word_table.rows[0].cells[1].text = "Pump", "Working"
    doc.save(str(root / "docs" / "pumps.docx"))


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    kg_dir, db, raw = tmp_path / "data" / "kg", tmp_path / "data" / "kg.db", tmp_path / "raw"
    (kg_dir / GEO_DIR).mkdir(parents=True)
    (kg_dir / GEO_DIR / "ADM2.ttl").write_text(_members("ADM2", {k: (v, None) for k, v in DISTRICTS.items()}))
    (kg_dir / GEO_DIR / "ADM3.ttl").write_text(_members("ADM3", UPAZILAS))
    index_directory(kg_dir, db, 0)
    _raw_files(raw)
    (raw / "river.toml").write_text(CONFIG, encoding="utf-8")
    monkeypatch.setenv("TEST_STATIONS_URL", f"sqlite:///{raw / 'stations.db'}")
    return kg_dir, db, raw / "river.toml"


def _objects(db: Path, subject: str, predicate_end: str) -> list[str]:
    conn = sqlite3.connect(db)
    try:
        return [r[0] for r in conn.execute("SELECT object FROM triples WHERE subject = ? AND predicate LIKE ?", (subject, f"%{predicate_end}"))]
    finally:
        conn.close()


def _one(store: KGStore, query: str, label: str) -> dict:
    hits = [r for r in store.search(query, federated=False)["results"] if r["label"] == label]
    assert len(hits) == 1, (query, label, hits)
    return hits[0]


def test_every_input_type_reaches_search(world, tmp_path: Path) -> None:
    kg_dir, db, config = world
    report = build(config, kg_dir, db, vision=FakeVision(), ask=fake_ask, jobs=2)
    index_directory(kg_dir, db, 0)

    counts = report["counts"]
    assert counts["table Households"] == 3
    assert counts["table Stations"] == 3
    assert counts["map Zones"] == 1 and counts["map Gauges"] == 2 and counts["map Unknown"] == 0
    assert counts["images"] == 1 and counts["documents"] == 3 and counts["claims"] == 1
    review = report["review_counts"]
    assert review == {
        "ambiguous_mention": 1,  # Kaliganj in running text
        "claim_rejected": 2,
        "conflicting_rows": 1,
        "duplicate_file": 1,
        "failed_file": 2,
        "missing_target": 1,  # station 99
        "no_coordinate_system": 1,
        "no_values": 1,
        "not_a_number": 1,
        "unmatched_name": 2,  # Dhakka, Nowhere
    }
    typo = next(i for i in report["review"] if "Dhakka" in i["message"])
    assert typo["suggestions"] == ["dhaka"] and typo["row"] == 7

    # The two places called Kaliganj are told apart by district, including through a Bangla alias.
    conn = sqlite3.connect(db)
    pairs = set(conn.execute(
        "SELECT a.object, b.object FROM triples a JOIN triples b ON a.subject = b.subject "
        "WHERE a.predicate LIKE '%#ADM3' AND b.predicate LIKE '%#households'"))
    conn.close()
    assert pairs == {(f"{PUBLIC}{GEO_DIR}ADM3#1", "1200"), (f"{PUBLIC}{GEO_DIR}ADM3#2", "900"), (f"{PUBLIC}{GEO_DIR}ADM3#3", "50")}

    store = KGStore(db)
    dataset = _one(store, "Households by district", "Households by district and year")
    assert dataset["kind"] == "Dataset"
    assert store.search("*", kind="Observation")["total"] == 3
    zone = _one(store, "Dhaka basin", "Dhaka basin")
    assert zone["kg_id"] == "datasets/river-health"
    area = float(_objects(db, zone["iri"], "#areaKm2")[0])
    assert area == pytest.approx(3385, rel=0.01)  # 0.6 x 0.5 degrees at 23.75 N, read from UTM
    assert _objects(db, _one(store, "Inside gauge", "Inside gauge")["iri"], "#sfWithin") == [zone["iri"]]
    assert _objects(db, _one(store, "Outside gauge", "Outside gauge")["iri"], "#sfWithin") == []

    photo = _one(store, "road 1", "road 1")["iri"]
    assert _objects(db, photo, "#sfWithin") == [zone["iri"]]
    assert _objects(db, photo, "#takenAt") == ["2024-07-01T10:30:00"]
    assert _objects(db, photo, "#latitude") == []  # exact positions are private by default

    figure = _one(store, "Turag river in July", "Figure 1: Turag river in July")
    assert _objects(db, figure["iri"], "#page") == ["1"]
    pier = store.search("North pier", federated=False)["results"][0]
    assert "Depth (m)" in pier["passage"] and pier["label"].endswith("p. 1 (table)")
    scan = next(r for r in store.search("embankment breached", federated=False)["results"])
    assert _objects(db, scan["iri"], "#extractionMethod") == ["vision model fake-vision"]
    assert _objects(db, scan["iri"], "#mentions") == [f"{PUBLIC}{GEO_DIR}ADM3#3"]
    assert store.search("বন্যা", federated=False)["results"][0]["label"].startswith("note")

    claim = _one(store, "supplies water", "dhaka supplies water to savar")
    assert _objects(db, claim["iri"], "#reviewStatus") == ["unreviewed"]
    # The indexer's streaming parser and rdflib must read the same facts from what was written.
    for path in (kg_dir / "datasets" / "river-health").rglob("*.ttl"):
        streamed = {(s, p, o, bool(lit)) for s, items in iter_turtle_blocks(path) for p, o, lit in items}
        parsed = {(str(s), str(p), str(o), isinstance(o, Literal)) for s, p, o in Graph().parse(str(path))}
        assert streamed == parsed, path


def test_vector_index_follows_the_kg(world, tmp_path: Path) -> None:
    kg_dir, db, config = world
    build(config, kg_dir, db, vision=FakeVision(), ask=fake_ask)
    index_directory(kg_dir, db, 0)
    index = PassageIndex(QdrantClient(path=str(tmp_path / "qdrant")), "fake:1b")
    first = sync(db, index, fake_embed, batch_size=2)
    assert first["embedded"] == first["passages"] > 3
    assert sync(db, index, fake_embed) == {"passages": first["passages"], "embedded": 0, "removed": 0}

    store = KGStore(db, tmp_path / "none.npz", index)
    query = "dyke failure"  # shares no word with the passage
    assert store.search(query)["total"] == 0
    top = store.search(query, query_embedding=fake_embed([query])[0])["results"][0]
    assert top["match_type"] == "semantic" and "embankment" in top["passage"]

    # Passages stay out of the entity vectors, which the linker loads whole.
    assert not any("/abox/passages/" in iri for iri, _ in load_entities(db, False))
    admin = KGAdmin(db, tmp_path / "a.db", tmp_path / "none.npz")
    assert not any("/abox/passages/" in iri for iri in admin.missing_embeddings(10_000))
    assert admin.embedding_texts([top["iri"]]) == []

    (config.parent / "docs" / "note.txt").write_text("Changed text.", encoding="utf-8")
    (config.parent / "docs" / "pumps.docx").unlink()
    build(config, kg_dir, db, vision=FakeVision(), ask=fake_ask)
    index_directory(kg_dir, db, 0)
    again = sync(db, index, fake_embed)
    assert again["embedded"] == 1 and again["removed"] >= 1


def test_search_survives_a_missing_vector_database(world) -> None:
    _, db, _ = world
    index = PassageIndex(QdrantClient(url="http://127.0.0.1:9", timeout=1, check_compatibility=False), "m")
    hits = KGStore(db, None, index).search("Dhaka", query_embedding=[0.1] * 16)["results"]
    assert hits[0]["label"] == "DHAKA"


def test_scans_without_a_vision_model_are_listed(world) -> None:
    kg_dir, db, config = world
    report = build(config, kg_dir, db, ask=fake_ask)
    assert report["review_counts"]["needs_ocr"] == 1


def test_a_good_build_is_never_lost(world) -> None:
    kg_dir, db, config = world
    build(config, kg_dir, db, ask=fake_ask)
    manifest = kg_dir / "datasets" / "river-health" / MANIFEST
    before = manifest.read_text()

    class Down(FakeVision):
        def ocr(self, image: bytes) -> str:
            raise httpx.ConnectError("tunnel is down")

    with pytest.raises(BuildError, match="unavailable"):
        build(config, kg_dir, db, vision=Down(), ask=fake_ask)
    assert manifest.read_text() == before

    foreign = kg_dir / "datasets" / "socioeconomic"
    foreign.mkdir()
    (foreign / "tbox.ttl").write_text("# published by hand")
    config.write_text(CONFIG.replace('"river-health"', '"socioeconomic"'), encoding="utf-8")
    with pytest.raises(BuildError, match="not made by this tool"):
        build(config, kg_dir, db, ask=fake_ask)
    assert (foreign / "tbox.ttl").read_text() == "# published by hand"


def test_small_rules() -> None:
    assert slug("ঢাকা") != slug("সিলেট") and slug("a b") == "a-b" and slug("a/b") != slug("a-b")
    assert _LEGACY_BANGLA_FONT.search("ABCDEF+SutonnyMJ") and not _LEGACY_BANGLA_FONT.search("ABCDEF+Kalpurush")
    long = "শব্দ " * 1000
    parts = chunk(long + "\n\nEnd.")
    assert max(map(len, parts)) <= 1200 and "".join("".join(parts).split()) == "".join((long + "End.").split())
    with pytest.raises(ValueError):
        _term("bad iri")
    text = "word " * 500
    assert compute_entity_row("u:1", [(PASSAGE_TEXT, text, 1)]).literals == text.strip()


def test_image_bytes_are_png() -> None:
    from ingest.documents import _png

    assert Image.open(io.BytesIO(_png(Image.new("CMYK", (5, 5))))).format == "PNG"


@pytest.mark.asyncio
async def test_ai_answers_receive_the_whole_passage(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.main import ollama

    prompts: list[str] = []

    async def generate(prompt: str, **_: object) -> dict:
        prompts.append(prompt)
        return {"response": "ok"}

    monkeypatch.setattr(ollama, "generate", generate)
    passage = "x" * 900 + " the final sentence"
    await ollama.generate_overview("q", [{"iri": "u:1", "label": "Report, p. 3", "snippets": ["text: x"], "passage": passage}])
    assert "the final sentence" in prompts[0]


def test_example_config_loads() -> None:
    from ingest.build import load_config

    assert load_config(Path(__file__).parent.parent / "examples" / "dataset.toml")["name"] == "river-health"
