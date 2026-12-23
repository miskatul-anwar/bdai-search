"""CSV, Excel and SQL tables to QB4OLAP observations or plain entities."""

from __future__ import annotations

import csv
import os
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterator

from ingest.graph import (
    DCT,
    KG,
    QB,
    QB4O,
    XSD,
    Lit,
    Review,
    camel,
    digest,
    lower_camel,
    slug,
)
from ingest.resolve import Resolver
from scripts.index_kg import RDF_TYPE

Row = dict[str, Any]


def read_rows(spec: dict[str, Any], root: Path) -> Iterator[Row]:
    if "url_env" in spec:
        yield from _sql_rows(spec)
        return
    path = root / spec["path"]
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook

        book = load_workbook(path, read_only=True, data_only=True)
        try:
            sheet = book[spec["sheet"]] if "sheet" in spec else book.worksheets[0]
            rows = sheet.iter_rows(values_only=True)
            header = [str(h).strip() if h is not None else "" for h in next(rows, ())]
            for values in rows:
                if any(v is not None for v in values):
                    yield {h: v for h, v in zip(header, values) if h}
        finally:
            book.close()
        return
    with open(path, encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh, delimiter="\t" if path.suffix.lower() == ".tsv" else ","):
            yield {k.strip(): v for k, v in row.items() if k}


def _sql_rows(spec: dict[str, Any]) -> Iterator[Row]:
    from sqlalchemy import MetaData, Table, create_engine, select, text

    url = os.getenv(spec["url_env"])
    if not url:
        raise ValueError(f"Set {spec['url_env']} to the database URL. Use a read-only account.")
    engine = create_engine(url)
    try:
        with engine.connect().execution_options(stream_results=True) as conn:
            if "query" in spec:
                query = text(spec["query"])
            else:
                query = select(Table(spec["table"], MetaData(), schema=spec.get("schema"), autoload_with=conn))
            for row in conn.execute(query).mappings():
                yield dict(row)
            conn.rollback()
    finally:
        engine.dispose()


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)  # Excel stores 2021 as 2021.0
    return str(value).strip()


def _number(value: Any) -> str:
    number = Decimal(_text(value).replace(",", ""))
    if not number.is_finite():
        raise InvalidOperation
    return format(number, "f")


def _check_columns(row: Row, wanted: list[str], source: str) -> None:
    missing = [c for c in wanted if c not in row]
    if missing:
        raise ValueError(f"{source}: no column {missing}. Found {sorted(row)}")


def build_table(kg: KG, spec: dict[str, Any], root: Path, resolver: Resolver, review: Review, source_iri: str | None) -> int:
    if spec.get("mode", "observations") == "entities":
        return _entities(kg, spec, root, resolver, review, source_iri)
    return _observations(kg, spec, root, resolver, review, source_iri)


class _Dimension:
    def __init__(self, kg: KG, key: str, cfg: dict[str, Any], resolver: Resolver) -> None:
        self.kg, self.key, self.cfg = kg, key, cfg
        self.column = cfg["column"]
        self.parent = cfg.get("parent")
        self.members = None
        if "members" in cfg:
            self.members = resolver.members(cfg["members"], cfg.get("aliases"))
            self.level = cfg.get("level") or self.members.level
            if not self.level:
                raise ValueError(f"Set 'level' for '{key}': its members do not name exactly one.")
        else:
            self.level = kg.entity(
                "tbox.ttl", kg.tbox(camel(key)), QB4O + "LevelProperty", cfg.get("label", self.column)
            )

    def resolve(self, value: str, parent: str | None, source: str, row: int, review: Review) -> str | None:
        if self.members is None:
            name = camel(self.key)
            return self.kg.entity(
                f"abox/{name}.ttl", self.kg.abox(name, slug(value)), QB4O + "LevelMember", value,
                (QB4O + "memberOf", self.level),
            )
        match = self.members.match(value, parent)
        if match.iri is None:
            review.add("unmatched_name", source, f"'{value}' {match.reason} in {self.members.path}",
                       row=row, column=self.column, suggestions=match.suggestions)
        return match.iri


def _observations(kg: KG, spec, root, resolver, review, source_iri) -> int:
    name, source = camel(spec["name"]), spec["name"]
    dims = {k: _Dimension(kg, k, c, resolver) for k, c in spec["dimensions"].items()}
    for dim in dims.values():
        if dim.parent and (dim.parent not in dims or list(dims).index(dim.parent) > list(dims).index(dim.key)):
            raise ValueError(f"{source}: parent '{dim.parent}' must be listed before '{dim.key}'.")
    dataset, structure = kg.tbox(name), kg.tbox(name + "Structure")
    kg.entity("tbox.ttl", dataset, QB + "DataSet", spec.get("title", spec["name"]),
              (QB + "structure", structure), (DCT + "source", source_iri),
              (DCT + "description", Lit(spec["description"]) if "description" in spec else None))
    kg.entity("tbox.ttl", structure, QB + "DataStructureDefinition", f"Structure of {spec.get('title', spec['name'])}")

    def component(key: str, predicate: str, target: str) -> None:
        iri = kg.entity("tbox.ttl", kg.tbox(f"{name}Component{camel(key)}"), QB + "ComponentSpecification",
                        f"{spec['name']} component {key}", (predicate, target))
        kg.add("tbox.ttl", structure, (QB + "component", iri))

    for key, dim in dims.items():
        component(key, QB4O + "level", dim.level)
    measures = {}
    for key, cfg in spec["measures"].items():
        unit = cfg.get("unit")
        iri = kg.define_property(lower_camel(key), cfg.get("label", cfg["column"]))
        kg.add("tbox.ttl", iri, (RDF_TYPE, QB + "MeasureProperty"), (DCT + "extent", Lit(unit) if unit else None))
        measures[key] = (cfg["column"], iri)
        component(key, QB + "measure", iri)

    seen: dict[str, dict[str, str]] = {}
    file = f"abox/{name}.ttl"
    columns = [d.column for d in dims.values()] + [c for c, _ in measures.values()]
    for number, row in enumerate(read_rows(spec, root), start=2):
        if number == 2:
            _check_columns(row, columns, source)
        keys: dict[str, str] = {}
        for key, dim in dims.items():
            value = _text(row.get(dim.column))
            if not value:
                review.add("empty_dimension", source, f"'{dim.column}' is empty; row left out", row=number)
                break
            iri = dim.resolve(value, keys.get(dim.parent) if dim.parent else None, source, number, review)
            if iri is None:
                break
            keys[key] = iri
        if len(keys) != len(dims):
            continue
        values: dict[str, str] = {}
        for column, iri in measures.values():
            if not _text(row.get(column)):
                continue
            try:
                values[iri] = _number(row[column])
            except InvalidOperation:
                review.add("not_a_number", source, f"'{row[column]}' in '{column}'; value left out", row=number)
        if not values:
            review.add("no_values", source, "No usable measure; row left out", row=number)
            continue
        obs_id = digest(*(f"{k}={v}" for k, v in keys.items()), size=20)
        if obs_id in seen:
            if seen[obs_id] != values:
                review.add("conflicting_rows", source, "Same dimensions as an earlier row, different values; first kept",
                           row=number, kept=list(seen[obs_id].values()), ignored=list(values.values()))
            continue
        seen[obs_id] = values
        kg.add(file, kg.abox(name, obs_id), (RDF_TYPE, QB + "Observation"), (QB + "dataSet", dataset),
               *((dims[k].level, v) for k, v in keys.items()),
               *((p, Lit(v, XSD + "decimal")) for p, v in values.items()))
    return len(seen)


def _entities(kg: KG, spec, root, resolver, review, source_iri) -> int:
    name, source = camel(spec["class"]), spec["name"]
    cls = kg.define_class(name, spec["class"])
    props = {c: kg.define_property(lower_camel(p), p) for c, p in spec.get("properties", {}).items()}
    links = {
        c: (kg.define_property(lower_camel(cfg["property"]), cfg["property"], link=True),
            resolver.members(cfg["members"], cfg.get("aliases")))
        for c, cfg in spec.get("links", {}).items()
    }
    # Foreign keys to another entity table in this same config.
    refs = {
        c: (kg.define_property(lower_camel(cfg["property"]), cfg["property"], link=True), camel(cfg["class"]))
        for c, cfg in spec.get("references", {}).items()
    }
    seen: set[str] = set()
    for number, row in enumerate(read_rows(spec, root), start=2):
        if number == 2:
            _check_columns(row, [spec["key"], spec["label"], *props, *links, *refs], source)
        key = _text(row.get(spec["key"]))
        if not key:
            review.add("empty_key", source, f"'{spec['key']}' is empty; row left out", row=number)
            continue
        if key in seen:
            review.add("duplicate_key", source, f"Key '{key}' repeats; first kept", row=number)
            continue
        seen.add(key)
        pairs: list[tuple[str, str | Lit | None]] = [(DCT + "identifier", Lit(key)), (DCT + "source", source_iri)]
        pairs += [(p, Lit(_text(row[c]))) for c, p in props.items() if _text(row.get(c))]
        for column, (prop, members) in links.items():
            value = _text(row.get(column))
            match = members.match(value) if value else None
            if match and match.iri:
                pairs.append((prop, match.iri))
            elif match:
                review.add("unmatched_name", source, f"'{value}' {match.reason} in {members.path}",
                           row=number, column=column, suggestions=match.suggestions)
        pairs += [(p, kg.abox(c2, slug(_text(row[c])))) for c, (p, c2) in refs.items() if _text(row.get(c))]
        kg.entity(f"abox/{name}.ttl", kg.abox(name, slug(key)), cls, _text(row.get(spec["label"])) or key, *pairs)
    return len(seen)
