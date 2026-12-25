"""Compact store for qb:Observation records (`data/observations.db`).

The main index keeps every record as text triples, about 4 KB each. Here a record is one row of
small integers (one per dimension member) plus its measures, about 20 bytes, so all the KG's
datasets fit on an ordinary machine. `scripts/index_observations.py` writes the file; the
analytics engine and the entity pages read it.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
QB_DATASET = "http://purl.org/linked-data/cube#dataSet"
QB_OBSERVATION = "http://purl.org/linked-data/cube#Observation"

SCHEMA_VERSION = "1"
BATCH = 20_000
# Dimensions with more members than this get an index; for smaller ones a scan finds matches fast.
INDEX_ABOVE = 200
# Seconds to wait while another process (the loader or the app) writes to the store on a slow disk.
LOCK_TIMEOUT = 60
# A measure repeats over a dimension when this share of at least this many comparable groups agree.
REPEAT_SHARE = 0.99
REPEAT_GROUPS = 100

# Districts that a source file lists under Dhaka's division code: dataset -> code in the file -> real code.
# No district has any of the codes on the left. In PopByAdm5ResLivpos the four Sylhet districts have only these
# codes; in PopByAdm5ResSexLiteracy five Rangpur districts are there twice, under these codes and the real ones.
MISCODED_DISTRICTS = {
    "PopByAdm5ResLivpos": {"3036": "6036", "3058": "6058", "3090": "6090", "3091": "6091"},
    "PopByAdm5ResSexLiteracy": {"3052": "5552", "3073": "5573", "3077": "5577", "3085": "5585", "3094": "5594"},
}

Triple = tuple[str, str, int]  # predicate, object, is_literal

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS members (id INTEGER PRIMARY KEY, iri TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS datasets (
    id INTEGER PRIMARY KEY,
    iri TEXT NOT NULL UNIQUE,
    record_prefix TEXT NOT NULL,   -- a record's IRI is this plus its name
    source_file TEXT NOT NULL,
    records INTEGER NOT NULL
);
-- Column c<position> of table obs_<dataset_id> holds this dimension or measure. Standard record
-- names are the member codes joined by "_" in `name_order` order, and are not stored. Any other
-- name is kept in the table's `name` column, as a full IRI when it lacks the usual prefix.
CREATE TABLE IF NOT EXISTS dataset_columns (
    dataset_id INTEGER NOT NULL,
    position INTEGER NOT NULL,
    predicate TEXT NOT NULL,
    is_measure INTEGER NOT NULL,
    name_order INTEGER,
    member_prefix TEXT,
    repeats_over TEXT,             -- measure only: dimension whose members all carry the same total
    PRIMARY KEY (dataset_id, position)
);
"""


class ObservationError(Exception):
    """Records that can't be stored without losing information."""


@dataclass
class LoadReport:
    dataset: str = ""
    records: int = 0
    repeated: int = 0  # the same record written more than once in the source
    without_figure: int = 0
    several_values: int = 0  # records giving more than one value for a figure, see _one_value
    moved: int = 0  # records put in the right district, see MISCODED_DISTRICTS
    moved_twice: int = 0  # records left out because the right district already had them
    repeats: dict[str, str] = field(default_factory=dict)  # measure -> dimension it repeats over
    missing: Counter[str] = field(default_factory=Counter)  # dimension -> records lacking it
    conflicts: int = 0  # second values for the same dimension; the last one is kept
    ignored: Counter[str] = field(default_factory=Counter)  # property that is no dimension or measure


@dataclass
class Dataset:
    id: int
    iri: str
    record_prefix: str
    source_file: str
    records: int
    dims: dict[str, str] = field(default_factory=dict)  # predicate -> column
    measures: dict[str, str] = field(default_factory=dict)
    repeats: dict[str, str] = field(default_factory=dict)  # measure -> dimension, see _repeated_over
    name_order: list[tuple[str, str]] = field(default_factory=list)  # (column, member IRI prefix) forming a name

    @property
    def table(self) -> str:
        return f"obs_{self.id}"


def local_name(iri: str) -> str:
    return iri.replace("#", "/").rsplit("/", 1)[-1]


def parse_number(raw: str) -> float | None:
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value == value and abs(value) != float("inf") else None


def number_text(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else repr(value)


def create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (SCHEMA_VERSION,))


def read_datasets(conn: sqlite3.Connection) -> list[Dataset]:
    found = {r[0]: Dataset(*r) for r in conn.execute("SELECT id, iri, record_prefix, source_file, records FROM datasets")}
    order: dict[int, list[tuple[int, str, str]]] = {i: [] for i in found}
    for ds_id, pos, predicate, is_measure, name_order, member_prefix, repeats_over in conn.execute(
        "SELECT dataset_id, position, predicate, is_measure, name_order, member_prefix, repeats_over "
        "FROM dataset_columns ORDER BY position"
    ):
        (found[ds_id].measures if is_measure else found[ds_id].dims)[predicate] = f"c{pos}"
        if repeats_over:
            found[ds_id].repeats[predicate] = repeats_over
        if name_order is not None:
            order[ds_id].append((name_order, f"c{pos}", member_prefix))
    for ds_id, cols in order.items():
        found[ds_id].name_order = [(c, head) for _, c, head in sorted(cols)]
    return list(found.values())


def remove_dataset(conn: sqlite3.Connection, iri: str) -> None:
    row = conn.execute("SELECT id FROM datasets WHERE iri = ?", (iri,)).fetchone()
    if row:
        conn.execute(f"DROP TABLE IF EXISTS obs_{row[0]}")
        conn.execute("DELETE FROM dataset_columns WHERE dataset_id = ?", row)
        conn.execute("DELETE FROM datasets WHERE id = ?", row)


def _split_iri(iri: str) -> tuple[str, str]:
    cut = max(iri.rfind("#"), iri.rfind("/")) + 1
    return iri[:cut], iri[cut:]


def _find_name_order(sample: list[tuple[str, dict[str, str]]]) -> list[str]:
    """The order in which member codes make up record names, or [] when names follow no pattern."""
    votes: Counter[tuple[str, ...]] = Counter()
    for name, dims in sample:
        parts = name.split("_")
        left = {p: local_name(o) for p, o in dims.items()}
        order = []
        for part in parts:
            hits = [p for p, code in left.items() if code == part]
            if len(hits) != 1:  # unknown, or two dimensions share a code: this record can't tell
                break
            order.append(hits[0])
            del left[hits[0]]
        if len(order) == len(parts) == len(dims):
            votes[tuple(order)] += 1
    return list(votes.most_common(1)[0][0]) if votes else []


def _real_area(iri: str, districts: dict[str, str]) -> str:
    """The IRI of an area, with the code of its district (the first four digits) corrected."""
    head, code = _split_iri(iri)
    return head + districts.get(code[:4], code[:4]) + code[4:]


def _one_value(found: list[float]) -> float:
    """The value of a figure that one record states several times.

    Two source files have such records, each in one district. In PopByAdm5ResLivpos the parts of an area were
    merged with their total ("3848", "2134", "5982"): the total counts. In PopByAdm5ResAge a record also holds the
    value of the age group before it: its own comes last. Both agree with the population in PopByAdm5ResSex.
    """
    largest = max(found)
    return largest if len(found) > 2 and largest * 2 == sum(found) else found[-1]


def load_dataset(
    conn: sqlite3.Connection,
    records: Iterable[tuple[str, list[Triple]]],
    measures: set[str],
    source_file: str,
) -> LoadReport:
    """Store the records of one dataset, replacing any earlier version of it."""
    report = LoadReport()
    ids: dict[str, int] = dict(conn.execute("SELECT iri, id FROM members"))
    known = len(ids)
    columns: dict[str, int] = {}  # predicate -> position
    heads: dict[str, str] = {}  # dimension -> IRI prefix of its members
    name_order: list[str] = []
    pending: list[tuple[str, dict[str, str], dict[str, float]]] = []
    prefix = ""
    moved: list[tuple[str]] = []  # stored names of the records put in another district

    # Rows are staged first: the columns are only certain once every record has been read.
    conn.execute("DROP TABLE IF EXISTS temp.staged")
    conn.execute("CREATE TEMP TABLE staged (name TEXT)")
    staged_columns = 0

    def is_standard(name: str, dims: dict[str, str]) -> bool:
        return (
            len(dims) == len(name_order) > 0
            and all(p in dims and _split_iri(dims[p])[0] == heads[p] for p in name_order)
            and "_".join(local_name(dims[p]) for p in name_order) == name
        )

    def flush() -> None:
        nonlocal name_order, staged_columns
        name_order = name_order or _find_name_order([(name, dims) for name, dims, _ in pending])
        while staged_columns < len(columns):
            conn.execute(f"ALTER TABLE temp.staged ADD COLUMN c{staged_columns}")
            staged_columns += 1
        rows = []
        for name, dims, values in pending:
            row: list[Any] = [None] * (staged_columns + 1)
            row[0] = None if is_standard(name, dims) else name
            for p, iri in dims.items():
                row[columns[p] + 1] = ids.setdefault(iri, len(ids) + 1)
            for p, value in values.items():
                row[columns[p] + 1] = value
            rows.append(row)
        pending.clear()
        conn.executemany(f"INSERT INTO staged VALUES ({', '.join('?' * (staged_columns + 1))})", rows)

    for iri, triples in records:
        dims: dict[str, str] = {}
        values: dict[str, float] = {}
        several: dict[str, list[float]] = {}
        dataset = ""
        for p, o, is_lit in triples:
            if p == QB_DATASET:
                dataset = o
            elif p == RDF_TYPE:
                continue
            elif p in measures and (number := parse_number(o)) is not None:
                if p in values:
                    several.setdefault(p, [values[p]]).append(number)
                values[p] = number
                columns.setdefault(p, len(columns))
            elif not is_lit and p not in measures:
                report.conflicts += dims.get(p, o) != o
                dims[p] = o
                columns.setdefault(p, len(columns))
                heads.setdefault(p, _split_iri(o)[0])
            else:
                report.ignored[local_name(p)] += 1
        if several:
            report.several_values += 1
            values |= {p: _one_value(found) for p, found in several.items()}
        head, name = _split_iri(iri)
        if not report.dataset:
            report.dataset, prefix = dataset, head
        if not dataset or dataset != report.dataset:
            raise ObservationError(f"{source_file}: {iri} belongs to {dataset or 'no dataset'}, not {report.dataset}")
        report.without_figure += not values
        name = name if head == prefix else iri
        districts = MISCODED_DISTRICTS.get(local_name(dataset), {})
        areas = {p: _real_area(o, districts) for p, o in dims.items() if local_name(p) == "ADM5"} if districts else {}
        if any(dims[p] != o for p, o in areas.items()):
            dims |= areas
            moved.append((name,))  # it keeps the name it was published under
        pending.append((name, dims, values))
        if len(pending) >= BATCH:
            flush()
    if not report.dataset:
        raise ObservationError(f"{source_file} holds no records")
    flush()
    if moved:
        _drop_moved_twins(conn, moved, columns, measures, report)
    # Ids are handed out in order, so the new members are the tail of the dict.
    conn.executemany("INSERT INTO members (iri, id) VALUES (?, ?)", list(ids.items())[known:])

    remove_dataset(conn, report.dataset)
    ds_id = conn.execute(
        "INSERT INTO datasets (iri, record_prefix, source_file, records) VALUES (?, ?, ?, 0)",
        (report.dataset, prefix, source_file),
    ).lastrowid
    conn.executemany(
        "INSERT INTO dataset_columns VALUES (?, ?, ?, ?, ?, ?, NULL)",
        [
            (ds_id, pos, p, int(p in measures), name_order.index(p) if p in name_order else None, heads.get(p))
            for p, pos in columns.items()
        ],
    )
    _store_rows(conn, f"obs_{ds_id}", columns, measures, report)
    conn.execute("UPDATE datasets SET records = ? WHERE id = ?", (report.records, ds_id))
    for measure in measures & columns.keys():
        over = _repeated_over(conn, f"obs_{ds_id}", columns, measures, measure)
        if over:
            report.repeats[local_name(measure)] = local_name(over)
            conn.execute(
                "UPDATE dataset_columns SET repeats_over = ? WHERE dataset_id = ? AND predicate = ?",
                (over, ds_id, measure),
            )
    return report


def _drop_moved_twins(
    conn: sqlite3.Connection, moved: list[tuple[str]], columns: dict[str, int], measures: set[str], report: LoadReport
) -> None:
    """Leave out moved records that the right district already has."""
    dims = [f"c{pos}" for p, pos in columns.items() if p not in measures]
    values = [f"c{pos}" for p, pos in columns.items() if p in measures]
    conn.execute("DROP TABLE IF EXISTS temp.moved")
    conn.execute("CREATE TEMP TABLE moved (name TEXT PRIMARY KEY)")
    conn.executemany("INSERT OR IGNORE INTO moved VALUES (?)", moved)
    conn.execute(f"CREATE INDEX temp.staged_dims ON staged ({', '.join(dims)})")
    same_place = " AND ".join(f"t.{d} IS s.{d}" for d in dims)
    same_values = " AND ".join(f"t.{v} IS s.{v}" for v in values) or "1"
    twins = (
        "SELECT s.rowid FROM staged s JOIN staged t ON "
        f"{same_place} WHERE s.name IN (SELECT name FROM moved) AND (t.name IS NULL OR t.name NOT IN (SELECT name FROM moved))"
    )
    differing = conn.execute(f"SELECT COUNT(*) FROM ({twins} AND NOT ({same_values}))").fetchone()[0]
    if differing:
        raise ObservationError(f"{differing} records of miscoded districts differ from those in the right district")
    report.moved_twice = conn.execute(f"DELETE FROM staged WHERE rowid IN ({twins})").rowcount
    report.moved = conn.execute("SELECT COUNT(*) FROM staged WHERE name IN (SELECT name FROM moved)").fetchone()[0]
    conn.execute("DROP INDEX temp.staged_dims")
    conn.execute("DROP TABLE temp.moved")


def _repeated_over(
    conn: sqlite3.Connection, table: str, columns: dict[str, int], measures: set[str], measure: str
) -> str | None:
    """The dimension whose members all carry the same value of `measure`, if there is one.

    The literacy data gives an area's whole population on both its male and its female record, for
    example. Adding such a figure up counts people more than once.
    """
    value = f"c{columns[measure]}"
    dims = {p: f"c{pos}" for p, pos in columns.items() if p not in measures}
    for dim, column in dims.items():
        rest = ", ".join(c for c in dims.values() if c != column)
        if not rest or conn.execute(f"SELECT COUNT(DISTINCT {column}) FROM {table}").fetchone()[0] > INDEX_ABOVE:
            continue
        groups, same = conn.execute(
            f"SELECT COUNT(*), SUM(low = high) FROM (SELECT MIN({value}) AS low, MAX({value}) AS high FROM {table} "
            f"GROUP BY {rest} HAVING COUNT({value}) > 1 AND MAX({value}) > 0)"
        ).fetchone()
        if groups >= REPEAT_GROUPS and same >= REPEAT_SHARE * groups:
            return dim
    return None


def _store_rows(
    conn: sqlite3.Connection, table: str, columns: dict[str, int], measures: set[str], report: LoadReport
) -> None:
    dims = [f"c{pos}" for p, pos in columns.items() if p not in measures]
    # A record is identified by its name, and a standard name says the same as its members.
    identity = ", ".join(["name", *(f"CASE WHEN name IS NULL THEN {d} END" for d in dims)])
    report.repeated = conn.execute(
        f"DELETE FROM staged WHERE rowid NOT IN (SELECT MAX(rowid) FROM staged GROUP BY {identity})"
    ).rowcount
    # Stored in order of the largest dimension (the areas), so an area's records sit together.
    sizes = {d: conn.execute(f"SELECT COUNT(DISTINCT {d}) FROM staged").fetchone()[0] for d in dims}
    order = ", ".join([*sorted(dims, key=lambda d: -sizes[d]), "rowid"])
    kinds = ", ".join(f"c{pos} {'REAL' if p in measures else 'INTEGER'}" for p, pos in columns.items())
    conn.execute(f"CREATE TABLE {table} (name TEXT, {kinds})")
    report.records = conn.execute(f"INSERT INTO {table} SELECT * FROM staged ORDER BY {order}").rowcount
    conn.execute("DROP TABLE staged")
    for d in dims:
        if sizes[d] > INDEX_ABOVE:
            conn.execute(f"CREATE INDEX {table}_{d} ON {table}({d})")
    conn.execute(f"CREATE INDEX {table}_name ON {table}(name) WHERE name IS NOT NULL")
    for p, pos in columns.items():
        lacking = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE c{pos} IS NULL").fetchone()[0]
        if lacking and p not in measures:
            report.missing[local_name(p)] = lacking


class ObservationStore:
    """Read access for the entity pages. Every call opens the file afresh, so it can be replaced."""

    def __init__(self, path: Path | None) -> None:
        self._path = path

    def _connect(self) -> sqlite3.Connection | None:
        if self._path is None or not self._path.exists():
            return None
        return sqlite3.connect(f"file:{self._path.resolve()}?mode=ro", uri=True, timeout=LOCK_TIMEOUT)

    def record(self, iri: str) -> tuple[str, list[Triple]] | None:
        """The source file and triples of one record."""
        conn = self._connect()
        if conn is None:
            return None
        with closing(conn):
            head, name = _split_iri(iri)
            for ds in read_datasets(conn):
                row = self._find(conn, ds, name if ds.record_prefix == head else iri)
                if row is None:
                    continue
                triples: list[Triple] = [(RDF_TYPE, QB_OBSERVATION, 0), (QB_DATASET, ds.iri, 0)]
                for p, col in ds.dims.items():
                    if row[col] is not None:
                        member = conn.execute("SELECT iri FROM members WHERE id = ?", (row[col],)).fetchone()[0]
                        triples.append((p, member, 0))
                triples += [(p, number_text(row[c]), 1) for p, c in ds.measures.items() if row[c] is not None]
                return ds.source_file, triples
        return None

    @staticmethod
    def _find(conn: sqlite3.Connection, ds: Dataset, name: str) -> dict[str, Any] | None:
        columns = [*ds.dims.values(), *ds.measures.values()]
        select = f"SELECT {', '.join(columns)} FROM {ds.table} WHERE "
        row = conn.execute(select + "name = ?", (name,)).fetchone()
        codes = name.split("_")
        if row is None and ds.name_order and len(codes) == len(ds.name_order):
            ids = []
            for (_, head), code in zip(ds.name_order, codes, strict=True):
                hit = conn.execute("SELECT id FROM members WHERE iri = ?", (head + code,)).fetchone()
                if hit is None:
                    return None
                ids.append(hit[0])
            where = " AND ".join(f"{c} = ?" for c, _ in ds.name_order)
            row = conn.execute(f"{select}name IS NULL AND {where}", ids).fetchone()
        return dict(zip(columns, row, strict=True)) if row else None

    def references(self, iri: str, limit: int) -> list[tuple[str, str, str]]:
        """(record, predicate, source file) for records of a member or dataset, a few from each dataset."""
        conn = self._connect()
        if conn is None:
            return []
        with closing(conn):
            datasets = read_datasets(conn)
            member = conn.execute("SELECT id FROM members WHERE iri = ?", (iri,)).fetchone()
            queues: list[Iterator[tuple[str, str, str]]] = []
            for ds in datasets:
                if ds.iri == iri:
                    queues.append(self._names(conn, ds, QB_DATASET, "1", (), limit))
                elif member:
                    queues += [self._names(conn, ds, p, f"o.{c} = ?", member, limit) for p, c in ds.dims.items()]
            out: list[tuple[str, str, str]] = []
            while queues and len(out) < limit:
                for queue in list(queues):
                    item = next(queue, None)
                    if item is None:
                        queues.remove(queue)
                    elif len(out) < limit:
                        out.append(item)
            return out

    @staticmethod
    def _names(
        conn: sqlite3.Connection, ds: Dataset, predicate: str, where: str, args: tuple[Any, ...], limit: int
    ) -> Iterator[tuple[str, str, str]]:
        joins = " ".join(f"LEFT JOIN members m{i} ON m{i}.id = o.{c}" for i, (c, _) in enumerate(ds.name_order))
        picked = ", ".join(["o.name", *(f"m{i}.iri" for i in range(len(ds.name_order)))])
        for name, *iris in conn.execute(
            f"SELECT {picked} FROM {ds.table} o {joins} WHERE {where} LIMIT ?", (*args, limit)
        ):
            name = name or "_".join(local_name(i) for i in iris)
            yield name if "://" in name else ds.record_prefix + name, predicate, ds.source_file

