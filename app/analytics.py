"""Deterministic analytics over the KG's qb:Observation records.

The language model never sees raw records and never writes a query. It picks an AnalyticsPlan
(dataset, measure, grouping, filters), which is validated against the catalog here and computed
by SQL over the compact record store. Every figure in an answer therefore comes from this module.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
import sqlite3
import threading
from collections import defaultdict
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app import observations
from app.observations import QB_DATASET, RDF_TYPE

log = logging.getLogger(__name__)

RDFS_LABEL = "http://www.w3.org/2000/01/rdf-schema#label"
QB_MEASURE = "http://purl.org/linked-data/cube#MeasureProperty"
QB4O_MEMBER_OF = "http://purl.org/qb4olap/cubes#memberOf"

MAX_ROWS = 50
MAX_SPLIT = 40  # levels with more members than this aren't listed on an entity page

# The KG labels its geography levels with whole sentences; these are the everyday names.
LEVEL_NAMES = {
    "ADM1": "division",
    "ADM2": "district",
    "ADM3": "upazila/thana",
    "ADM4": "union/ward",
    "ADM5": "mouza/mahalla",
}
ADMIN_WORDS = {
    "division", "district", "zila", "zilla", "upazila", "upazilla", "thana", "union",
    "paurashava", "bibhag", "area", "areas",
}
# Official respellings (2018) -> the spellings used in the KG.
SPELLINGS = {
    "chattogram": "chittagong",
    "barishal": "barisal",
    "cumilla": "comilla",
    "jashore": "jessore",
    "bogura": "bogra",
}


class AnalyticsError(ValueError):
    """The question cannot be computed; the message is safe to show to the user."""


class PlanFilter(BaseModel):
    level: str = Field(..., min_length=1, max_length=80)
    values: list[str] = Field(..., min_length=1, max_length=20)


class AnalyticsPlan(BaseModel):
    dataset: str = Field(..., min_length=1, max_length=200)
    measure: str | None = Field(None, max_length=200)
    aggregate: Literal["sum", "avg", "count"] = "sum"
    group_by: list[str] = Field(default_factory=list, max_length=2)
    filters: list[PlanFilter] = Field(default_factory=list, max_length=6)
    order: Literal["desc", "asc"] = "desc"
    limit: int = Field(10, ge=1, le=MAX_ROWS)


@dataclass
class _Member:
    iri: str
    code: str
    level: str
    name: str
    parents: list[str] = field(default_factory=list)


@dataclass
class _Cube:
    name: str
    iri: str
    measures: dict[str, str] = field(default_factory=dict)  # local name -> label
    withheld: dict[str, str] = field(default_factory=dict)  # measure that can't be added up -> why
    levels: dict[str, str] = field(default_factory=dict)  # reachable level -> base level
    records: int = 0  # records that state at least one measure
    table: str = ""
    columns: dict[str, str] = field(default_factory=dict)  # base level or measure -> table column
    present: dict[str, dict[str, int]] = field(default_factory=dict)  # base level -> member IRI -> stored id
    in_memory: bool = False


@dataclass
class _Definitions:
    """What the main index says about the records: areas and categories, measures and datasets."""

    members: dict[str, _Member] = field(default_factory=dict)
    measures: dict[str, str] = field(default_factory=dict)  # IRI -> label
    datasets: list[str] = field(default_factory=list)


def _local(iri: str) -> str:
    return re.split(r"[#/]", iri)[-1]


def _clean(value: float) -> int | float:
    return int(value) if float(value).is_integer() else round(value, 2)


def figure_name(definitions: _Definitions, predicate: str) -> str:
    """Name of a figure. Some have a sentence as their label: "It represents the number of …"."""
    label = definitions.measures.get(predicate, _local(predicate))
    return re.sub(r"^it represents (?:the )?(\w)", lambda m: m[1].upper(), label, flags=re.IGNORECASE)


def fmt(value: int | float) -> str:
    return f"{value:,}"


def level_name(level: str) -> str:
    return LEVEL_NAMES.get(level) or re.sub(r"(?<=[a-z])(?=[A-Z])", " ", level).lower()


def normalize_name(raw: str) -> str:
    words = re.sub(r"[\W_]+", " ", raw.casefold()).split()
    kept = [w for w in words if w not in ADMIN_WORDS] or words
    return " ".join(SPELLINGS.get(w, w) for w in kept)


class AnalyticsEngine:
    """Calculates over the compact record store, reloading when it or the main index changes.

    Datasets that are only in the main index (added through the admin API, say) are copied into an
    in-memory store of the same layout, so every calculation takes the same path.
    """

    def __init__(self, db_path: Path, observations_path: Path | None = None) -> None:
        self._db_path = db_path
        self._observations_path = observations_path
        self._memory: sqlite3.Connection | None = None
        self._lock = threading.RLock()
        self._signature: tuple[Any, ...] | None = None
        self._members: dict[str, _Member] = {}
        self._by_code: dict[tuple[str, str], _Member] = {}
        self._ancestors: dict[str, dict[str, str]] = {}
        self._placed_by_code: set[str] = set()
        self._level_cache: dict[tuple[str, str], set[str]] = {}
        self._cubes: dict[str, _Cube] = {}
        self._empty_datasets: list[str] = []

    # --- loading ---

    @staticmethod
    def _file_signature(path: Path | None) -> list[Any]:
        sig: list[Any] = []
        for p in (path, Path(f"{path}-wal")) if path else ():
            try:
                st = p.stat()
                # An empty WAL holds no changes; opening the database may create one.
                sig.append([st.st_mtime_ns, st.st_size] if st.st_size else None)
            except FileNotFoundError:
                sig.append(None)
        return sig

    def _current_signature(self) -> tuple[Any, ...]:
        return (self._file_signature(self._db_path), self._file_signature(self._observations_path))

    def ensure_loaded(self) -> None:
        with self._lock:
            if not self._db_path.exists():
                raise AnalyticsError("The knowledge graph index has not been built yet.")
            sig = self._current_signature()
            if sig != self._signature:
                saved = self._load()
                # Saving the definitions touches the store, which must not count as a change.
                self._signature = (sig[0], self._file_signature(self._observations_path)) if saved else sig

    @contextmanager
    def _connect(self, in_memory: bool = False) -> Iterator[sqlite3.Connection]:
        """The record store. The file is opened afresh each time, so it can be replaced meanwhile."""
        if in_memory:
            assert self._memory is not None
            yield self._memory
        else:
            assert self._observations_path is not None
            uri = f"file:{self._observations_path.resolve()}?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=observations.LOCK_TIMEOUT)) as conn:
                yield conn

    def _load(self) -> bool:
        """Read definitions and datasets. True when the definitions were saved for the next start."""
        main_signature = self._file_signature(self._db_path)
        stored: list[observations.Dataset] = []
        definitions: _Definitions | None = None
        if self._observations_path and self._observations_path.exists():
            with self._connect() as conn:
                stored = observations.read_datasets(conn)
                definitions = self._saved_definitions(conn, main_signature)

        saved = False
        if self._memory:
            self._memory.close()
            self._memory = None
        if definitions is None:
            definitions, unstored = self._scan_index({d.iri for d in stored}, {d.record_prefix for d in stored})
            if unstored:
                self._memory = sqlite3.connect(":memory:", check_same_thread=False)
                observations.create_schema(self._memory)
                for records in unstored.values():
                    observations.load_dataset(self._memory, records, set(definitions.measures), "")
            elif stored:
                saved = self._save_definitions(definitions, main_signature)

        cubes: list[_Cube] = []
        if stored:
            with self._connect() as conn:
                cubes += [self._read_cube(conn, d, definitions) for d in stored]
        if self._memory:
            in_memory = observations.read_datasets(self._memory)
            cubes += [self._read_cube(self._memory, d, definitions, in_memory=True) for d in in_memory]
        self._index(definitions, cubes)
        return saved

    def _scan_index(
        self, stored: set[str], stored_prefixes: set[str]
    ) -> tuple[_Definitions, dict[str, list[tuple[str, list[observations.Triple]]]]]:
        """Definitions from the main index, plus the records of datasets that aren't in the store."""
        with closing(sqlite3.connect(f"file:{self._db_path.resolve()}?mode=ro", uri=True)) as conn:
            kinds = {
                iri: kind
                for iri, kind in conn.execute(
                    "SELECT iri, kind FROM entities WHERE kind IN ('Observation', 'LevelMember', 'Dataset')"
                )
                if kind != "Observation" or iri[: len(iri) - len(_local(iri))] not in stored_prefixes
            }
            facts: dict[str, list[observations.Triple]] = defaultdict(list)
            # Measures are found by RDF type: the index files them under more than one kind.
            measure_iris: set[str] = set()
            labels: dict[str, str] = {}
            # One sequential scan: per-subject index lookups are far slower on a cold disk.
            for s, p, o, lit in conn.execute("SELECT subject, predicate, object, is_literal FROM triples"):
                if s in kinds:
                    facts[s].append((p, o, lit))
                elif p == RDF_TYPE and o == QB_MEASURE:
                    measure_iris.add(s)
                elif p == RDFS_LABEL and lit:
                    labels.setdefault(s, o)

        found = _Definitions(measures={iri: labels.get(iri, _local(iri)) for iri in measure_iris})
        unstored: dict[str, list[tuple[str, list[observations.Triple]]]] = defaultdict(list)
        for iri, kind in kinds.items():
            if kind == "Dataset":
                found.datasets.append(iri)
            elif kind == "Observation":
                dataset = next((o for p, o, _ in facts[iri] if p == QB_DATASET), None)
                if dataset and dataset not in stored:
                    unstored[dataset].append((iri, facts[iri]))
            else:
                level = next((_local(o) for p, o, _ in facts[iri] if p == QB4O_MEMBER_OF), "")
                if level:
                    named = [o for p, o, lit in facts[iri] if lit and (p == RDFS_LABEL or p.endswith("Name"))]
                    parents = [o for p, o, lit in facts[iri] if not lit and p != QB4O_MEMBER_OF and "#in" in p]
                    code = _local(iri)
                    name = (named[0].strip() if named else "") or f"code {code}"
                    found.members[iri] = _Member(iri, code, level, name, parents)
        return found, unstored

    @staticmethod
    def _saved_definitions(conn: sqlite3.Connection, main_signature: list[Any]) -> _Definitions | None:
        """Definitions saved by an earlier start, unless the main index has changed since."""
        row = conn.execute("SELECT value FROM meta WHERE key = 'definitions'").fetchone()
        raw = json.loads(row[0]) if row else {}
        if raw.get("signature") != main_signature:
            return None
        return _Definitions({m[0]: _Member(*m) for m in raw["members"]}, raw["measures"], raw["datasets"])

    def _save_definitions(self, found: _Definitions, main_signature: list[Any]) -> bool:
        members = [[m.iri, m.code, m.level, m.name, m.parents] for m in found.members.values()]
        raw = {
            "signature": main_signature,
            "members": members,
            "measures": found.measures,
            "datasets": found.datasets,
        }
        try:
            with closing(sqlite3.connect(self._observations_path, timeout=observations.LOCK_TIMEOUT)) as conn, conn:
                conn.execute(
                    "INSERT OR REPLACE INTO meta VALUES ('definitions', ?)", (json.dumps(raw, ensure_ascii=False),)
                )
            return True
        except sqlite3.Error as exc:
            log.warning("Could not save the area hierarchy; the next start will be slower: %s", exc)
            return False

    @staticmethod
    def _read_cube(
        conn: sqlite3.Connection, ds: observations.Dataset, definitions: _Definitions, in_memory: bool = False
    ) -> _Cube:
        cube = _Cube(_local(ds.iri), ds.iri, table=ds.table, in_memory=in_memory)
        for predicate, dim in ds.repeats.items():
            cube.withheld[_local(predicate)] = (
                f"In {cube.name}, “{figure_name(definitions, predicate)}” gives the same total for "
                f"every {level_name(_local(dim))}, so adding it up would count more than once."
            )
        usable = {p: c for p, c in ds.measures.items() if p not in ds.repeats}
        for predicate, column in usable.items():
            cube.measures[_local(predicate)] = figure_name(definitions, predicate)
            cube.columns[_local(predicate)] = column
        for predicate, column in ds.dims.items():
            cube.columns[_local(predicate)] = column
            cube.present[_local(predicate)] = dict(
                conn.execute(
                    f"SELECT iri, id FROM members WHERE id IN (SELECT DISTINCT {column} FROM {ds.table})"
                )
            )
        if usable:
            stated = " OR ".join(f"{c} IS NOT NULL" for c in usable.values())
            cube.records = conn.execute(f"SELECT COUNT(*) FROM {ds.table} WHERE {stated}").fetchone()[0]
        return cube

    def _index(self, definitions: _Definitions, cubes: list[_Cube]) -> None:
        self._members = members = definitions.members
        self._by_code = {(self._namespace(m.iri), m.code): m for m in members.values()}
        self._ancestors = {}
        self._placed_by_code = set()
        self._level_cache = {}
        self._cubes = {c.name: c for c in cubes if c.records}
        for cube in self._cubes.values():
            for base, present in cube.present.items():
                cube.levels[base] = base
                for iri in present:
                    for level in self._rollup(iri):
                        cube.levels.setdefault(level, base)
        self._empty_datasets = sorted(
            _local(i) for i in definitions.datasets if _local(i) not in self._cubes
        )

    @staticmethod
    def _namespace(iri: str) -> str:
        return iri.split("/abox/")[0]

    def _parents_of(self, iri: str) -> tuple[list[_Member], bool]:
        """Linked parents, or the nearest unit by code prefix (and True) when the KG has none.

        Area codes nest (district 2003 > mouza 20031402400), so a record whose unit is missing
        from the geography dimension can still be counted in the right district.
        """
        member = self._members.get(iri)
        linked = [self._members[p] for p in (member.parents if member else []) if p in self._members]
        if linked or (member and not member.parents):
            return linked, False
        code, ns = _local(iri), self._namespace(iri)
        if code.isdigit():
            for end in range(len(code) - 1, 1, -1):
                hit = self._by_code.get((ns, code[:end]))
                if hit:
                    return [hit], True
        return [], False

    def _rollup(self, iri: str) -> dict[str, str]:
        """Map each level to the member that contains `iri` at that level."""
        cached = self._ancestors.get(iri)
        if cached is not None:
            return cached
        out: dict[str, str] = {}
        member = self._members.get(iri)
        if member:
            out[member.level] = iri
        self._ancestors[iri] = out  # set before recursing, so a cyclic hierarchy terminates
        parents, guessed = self._parents_of(iri)
        if guessed or any(p.iri in self._placed_by_code for p in parents if self._rollup(p.iri)):
            self._placed_by_code.add(iri)
        for parent in parents:
            for level, target in self._rollup(parent.iri).items():
                out.setdefault(level, target)
        return out

    def _member_at(self, iri: str | None, level: str, base: str) -> str | None:
        if iri is None:
            return None
        return iri if level == base else self._rollup(iri).get(level)

    # --- catalog ---

    def _level_members(self, cube: _Cube, level: str) -> set[str]:
        cached = self._level_cache.get((cube.name, level))
        if cached is not None:
            return cached
        base = cube.levels[level]
        found = {m for iri in cube.present[base] if (m := self._member_at(iri, level, base))}
        self._level_cache[(cube.name, level)] = found
        return found

    def catalog(self) -> dict[str, Any]:
        with self._lock:
            self.ensure_loaded()
            return self._catalog()

    def _catalog(self) -> dict[str, Any]:
        datasets = []
        for cube in sorted(self._cubes.values(), key=lambda c: c.name):
            levels = []
            for level in sorted(cube.levels):
                if level.endswith("All"):
                    continue
                found = self._level_members(cube, level)
                entry: dict[str, Any] = {"level": level, "meaning": level_name(level), "members": len(found)}
                if len(found) <= 70:
                    entry["values"] = sorted(self._name(i) for i in found)
                levels.append(entry)
            datasets.append(
                {
                    "dataset": cube.name,
                    "records": cube.records,
                    "measures": [{"measure": k, "meaning": v} for k, v in sorted(cube.measures.items())],
                    "levels": levels,
                }
            )
        return {"datasets": datasets, "datasets_without_records": list(self._empty_datasets)}

    def _name(self, iri: str) -> str:
        member = self._members.get(iri)
        return member.name if member else f"code {_local(iri)}"

    # --- execution ---

    @staticmethod
    def _pick(wanted: str, options: dict[str, Any], what: str) -> str:
        for opt in options:
            if opt.casefold() == wanted.strip().casefold():
                return opt
        raise AnalyticsError(f"There is no {what} called “{wanted}”. Available: {', '.join(sorted(options))}.")

    def _resolve_filter(self, cube: _Cube, level: str, raw: str, narrowed: bool) -> set[str]:
        present = self._level_members(cube, level)
        wanted = normalize_name(raw)
        code = raw.strip().removeprefix("code ").strip()
        hits = {i for i in present if normalize_name(self._name(i)) == wanted} or {
            i for i in present if _local(i) == code
        }
        if not hits:
            names = {normalize_name(self._name(i)): self._name(i) for i in present}
            close = [names[n] for n in difflib.get_close_matches(wanted, list(names), n=3, cutoff=0.7)]
            hint = f" Did you mean {' or '.join(close)}?" if close else ""
            raise AnalyticsError(f"I couldn't find a {level_name(level)} called “{raw}” in the records.{hint}")
        if len(hits) > 1 and not narrowed:
            options = "; ".join(sorted(self._qualified(i) for i in hits)[:6])
            raise AnalyticsError(
                f"More than one {level_name(level)} is called “{raw}”: {options}. Please say which one you mean."
            )
        return hits

    def _qualified(self, iri: str) -> str:
        parents = [p.name for p in self._parents_of(iri)[0]]
        return f"{self._name(iri)} ({parents[0]})" if parents else self._name(iri)

    def run(self, plan: AnalyticsPlan) -> dict[str, Any]:
        with self._lock:
            self.ensure_loaded()
            return self._run(plan)

    def _run(self, plan: AnalyticsPlan) -> dict[str, Any]:
        if plan.dataset in self._empty_datasets:
            raise AnalyticsError(
                f"The dataset {plan.dataset} is defined in the knowledge graph, but its records haven't been "
                f"loaded, so there is nothing to calculate. Datasets with records: {', '.join(sorted(self._cubes))}."
            )
        cube = self._cubes[self._pick(plan.dataset, self._cubes, "dataset with records")]
        if plan.measure:
            for name, reason in cube.withheld.items():
                if plan.measure.strip().casefold() == name.casefold():
                    raise AnalyticsError(f"{reason} Available: {', '.join(sorted(cube.measures))}.")
            measure = self._pick(plan.measure, cube.measures, "measure")
        elif len(cube.measures) == 1:
            measure = next(iter(cube.measures))
        else:
            raise AnalyticsError(f"Please choose a measure: {', '.join(sorted(cube.measures))}.")
        groups = list(dict.fromkeys(self._pick(g, cube.levels, "level") for g in plan.group_by))

        filters: list[tuple[str, set[str], list[str]]] = []
        wanted_levels = [self._pick(f.level, cube.levels, "level") for f in plan.filters]
        for flt, level in zip(plan.filters, wanted_levels, strict=True):
            narrowed = any(o != level and cube.levels[o] == cube.levels[level] for o in wanted_levels)
            allowed: set[str] = set()
            for value in flt.values:
                allowed |= self._resolve_filter(cube, level, value, narrowed)
            filters.append((level, allowed, sorted(self._name(i) for i in allowed)))

        sums: dict[tuple[str | None, ...], float] = defaultdict(float)
        counts: dict[tuple[str | None, ...], int] = defaultdict(int)
        by_code = 0
        # Base levels whose hierarchy this query climbs.
        rolled_up = {cube.levels[lv] for lv in [*groups, *(f[0] for f in filters)] if cube.levels[lv] != lv}
        bases = sorted({cube.levels[g] for g in groups} | rolled_up)
        for iris, (value, n) in self._totals(cube, [measure], bases, [(lv, ok) for lv, ok, _ in filters]):
            key = tuple(self._member_at(iris[cube.levels[g]], g, cube.levels[g]) for g in groups)
            sums[key] += value
            counts[key] += n
            by_code += n * any(iris[b] in self._placed_by_code for b in rolled_up)

        records = sum(counts.values())
        if not records:
            raise AnalyticsError("No records match those filters.")
        total = sum(sums.values())

        def value_of(key: tuple[str | None, ...]) -> float:
            if plan.aggregate == "count":
                return counts[key]
            return sums[key] / counts[key] if plan.aggregate == "avg" else sums[key]

        placed = [k for k in sums if None not in k]
        unplaced = [k for k in sums if None in k]
        sign = -1 if plan.order == "desc" else 1
        names = {i: self._name(i) for k in placed for i in k if i}
        # Units that share a name ("Kotwali Thana") are told apart by their parent.
        seen: dict[tuple[str, str], int] = defaultdict(int)
        for iri, name in names.items():
            seen[(self._namespace(iri), normalize_name(name))] += 1
        for iri, name in names.items():
            if seen[(self._namespace(iri), normalize_name(name))] > 1:
                names[iri] = self._qualified(iri)
        placed.sort(key=lambda k: (sign * value_of(k), [names[i] for i in k if i]))

        overall = {"sum": total, "avg": total / records, "count": records}[plan.aggregate]
        rows = []
        for rank, key in enumerate(placed[: plan.limit] if groups else [], start=1):
            row: dict[str, Any] = {
                "rank": rank,
                "group": {g: names[i] for g, i in zip(groups, key, strict=True) if i},
                "iris": list(key),
                "value": _clean(value_of(key)),
                "records": counts[key],
            }
            if plan.aggregate != "avg" and overall:
                row["share_pct"] = round(100 * value_of(key) / overall, 1)
            rows.append(row)

        return {
            "dataset": cube.name,
            "dataset_iri": cube.iri,
            "measure": measure,
            "measure_label": cube.measures[measure],
            "aggregate": plan.aggregate,
            "group_by": groups,
            "filters": [{"level": lv, "values": vals} for lv, _, vals in filters],
            "order": plan.order,
            "overall": _clean(overall),
            "records": records,
            "groups_total": len(placed) if groups else 0,
            "rows": rows,
            "notes": self._notes(cube, measure, plan, groups, by_code, unplaced, sums, counts),
        }

    def _totals(
        self, cube: _Cube, measures: list[str], bases: list[str], filters: list[tuple[str, set[str]]]
    ) -> list[tuple[dict[str, str | None], tuple[Any, ...]]]:
        """(member per base level, (sum, count) of each measure in turn) for every combination on record."""
        where = [" OR ".join(f"{cube.columns[m]} IS NOT NULL" for m in measures)]
        args = []
        for level, allowed in filters:
            base = cube.levels[level]
            ids = [i for iri, i in cube.present[base].items() if self._member_at(iri, level, base) in allowed]
            where.append(f"{cube.columns[base]} IN (SELECT value FROM json_each(?))")
            args.append(json.dumps(ids))
        columns = [cube.columns[b] for b in bases]
        picked = [*columns, *(f"SUM({cube.columns[m]}), COUNT({cube.columns[m]})" for m in measures)]
        sql = f"SELECT {', '.join(picked)} FROM {cube.table} WHERE {' AND '.join(f'({w})' for w in where)}"
        if columns:
            sql += f" GROUP BY {', '.join(columns)}"
        with self._connect(cube.in_memory) as conn:
            rows = conn.execute(sql, args).fetchall()
        iri_of = [{i: iri for iri, i in cube.present[b].items()} for b in bases]
        return [
            (
                {b: iris.get(i) for b, iris, i in zip(bases, iri_of, row[: len(bases)], strict=True)},
                tuple(v or 0 for v in row[len(bases) :]),
            )
            for row in rows
        ]

    def figures(self, iri: str) -> list[dict[str, Any]]:
        """Totals for one area or category from every dataset that covers it, split by its other levels."""
        with self._lock:
            self.ensure_loaded()
            out = []
            for cube in sorted(self._cubes.values(), key=lambda c: c.name):
                level = next((lv for lv in cube.levels if iri in self._level_members(cube, lv)), None)
                if level is None or level.endswith("All"):
                    continue
                splits = [
                    b for b, present in sorted(cube.present.items())
                    if b != cube.levels[level] and len(present) <= MAX_SPLIT
                ]
                measures = sorted(cube.measures)
                totals = [0.0] * len(measures)
                records = [0] * len(measures)
                parts: dict[str, dict[str | None, list[float]]] = {
                    b: defaultdict(lambda: [0.0] * len(measures)) for b in splits
                }
                for iris, row in self._totals(cube, measures, splits, [(level, {iri})]):
                    for i in range(len(measures)):
                        totals[i] += row[2 * i]
                        records[i] += row[2 * i + 1]
                        for b in splits:
                            parts[b][iris[b]][i] += row[2 * i]
                if not any(records):
                    continue
                out.append(
                    {
                        "dataset": cube.name,
                        "dataset_iri": cube.iri,
                        "measures": [
                            {"measure": m, "label": cube.measures[m], "total": _clean(t), "records": n}
                            for m, t, n in zip(measures, totals, records, strict=True)
                        ],
                        "splits": [
                            {
                                "level": b,
                                "meaning": level_name(b),
                                "rows": [
                                    {
                                        "iri": member,
                                        "name": self._name(member) if member else "not stated",
                                        "values": [_clean(v) for v in values],
                                    }
                                    for member, values in sorted(parts[b].items(), key=lambda kv: -kv[1][0])
                                ],
                            }
                            for b in splits
                        ],
                    }
                )
            return out

    def _notes(
        self,
        cube: _Cube,
        measure: str,
        plan: AnalyticsPlan,
        groups: list[str],
        by_code: int,
        unplaced: list[tuple[str | None, ...]],
        sums: dict[tuple[str | None, ...], float],
        counts: dict[tuple[str | None, ...], int],
    ) -> list[str]:
        notes: list[str] = []
        label = cube.measures[measure].lower()
        for level, base in sorted(cube.levels.items()):
            if level != base:
                continue
            found = self._level_members(cube, level)
            if len(found) == 1:
                iri = next(iter(found))
                unnamed = "" if self._name(iri) != f"code {_local(iri)}" else ", which the knowledge graph doesn't name"
                notes.append(
                    f"Every record in this dataset has the same {level_name(level)} value "
                    f"({self._name(iri)}{unnamed}). These are counts for that one category, not a rate: "
                    f"the dataset has no overall {label} to compare against."
                )
        if plan.aggregate == "avg":
            notes.append("The average is per record in the dataset, not per area shown.")
        if by_code:
            notes.append(
                f"{fmt(by_code)} records belong to areas with gaps in the geography data. "
                "They were placed using their area code."
            )
        if unplaced:
            n = sum(counts[k] for k in unplaced)
            notes.append(
                f"{fmt(n)} records ({label}: {fmt(_clean(sum(sums[k] for k in unplaced)))}) don't state "
                f"their {' or '.join(level_name(g) for g in groups)}, so they are left out of the table."
            )
        return notes


# --- the catalog as the model sees it ---


def compact_catalog(catalog: dict[str, Any]) -> dict[str, Any]:
    """The same catalog with each level described once, however many datasets share it.

    Every dataset repeats the divisions and districts, so listing them per dataset would fill the
    model's context window. A level's values are those of all its datasets together; the engine
    still checks a plan against the chosen dataset.
    """
    levels: dict[str, dict[str, Any]] = {}
    datasets = []
    for ds in catalog["datasets"]:
        for lv in ds["levels"]:
            seen = levels.setdefault(lv["level"], {"meaning": lv["meaning"], "members": 0, "values": []})
            seen["members"] = max(seen["members"], lv["members"])
            if "values" not in lv or "values" not in seen:
                seen.pop("values", None)
            else:
                seen["values"] = sorted({*seen["values"], *lv["values"]})
        datasets.append(
            {
                "dataset": ds["dataset"],
                "measures": {m["measure"]: m["meaning"] for m in ds["measures"]},
                "levels": [lv["level"] for lv in ds["levels"]],
            }
        )
    for lv in levels.values():
        if "values" in lv:
            del lv["members"]
    return {"levels": levels, "datasets": datasets, "datasets_without_records": catalog["datasets_without_records"]}


# --- turning results into text ---

AGGREGATE_NAMES = {"sum": "Total", "avg": "Average", "count": "Number of records for"}


def describe(result: dict[str, Any]) -> str:
    """A plain sentence with the headline figures, used when the model's wording is unusable."""
    where = "; ".join(f"{level_name(f['level'])}: {', '.join(f['values'])}" for f in result["filters"])
    what = f"{AGGREGATE_NAMES[result['aggregate']]} {result['measure_label'].lower()}"
    text = f"{what}{f' ({where})' if where else ''}: **{fmt(result['overall'])}**."
    if result["rows"]:
        top = result["rows"][0]
        extreme = "Highest" if result["order"] == "desc" else "Lowest"
        text += f" {extreme}: **{' / '.join(top['group'].values())}** with {fmt(top['value'])}."
    return text


def render(result: dict[str, Any], explanation: str | None = None) -> str:
    """Prose, then the computed table and caveats, which are never left to the model."""
    parts = [explanation or describe(result)]
    rows = result["rows"]
    if rows:
        shares = any("share_pct" in r for r in rows)
        heads = ["#", *(level_name(g).capitalize() for g in result["group_by"]), result["measure_label"]]
        if shares:
            heads.append("Share")
        table = ["| " + " | ".join(heads) + " |", "|" + " --- |" * len(heads)]
        for r in rows:
            cells = [str(r["rank"]), *(n.replace("|", "/") for n in r["group"].values()), fmt(r["value"])]
            if shares:
                cells.append(f"{r.get('share_pct', 0)}%")
            table.append("| " + " | ".join(cells) + " |")
        parts.append("\n".join(table))
        if result["groups_total"] > len(rows):
            parts.append(f"Showing {len(rows)} of {fmt(result['groups_total'])}.")
    if result["notes"]:
        parts.append("\n".join(f"> {n}" for n in result["notes"]))
    return "\n\n".join(parts)


NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def numbers_are_grounded(text: str, result: dict[str, Any], question: str) -> bool:
    """True when every number in `text` appears in the computed result or the question."""

    def numbers(raw: str) -> set[float]:
        return {float(m.replace(",", "")) for m in NUMBER_RE.findall(raw)}

    allowed = numbers(question) | numbers(" ".join(result["notes"]))
    allowed |= {float(result["overall"]), float(result["records"]), float(result["groups_total"])}
    allowed.add(float(len(result["rows"])))
    for r in result["rows"]:
        allowed |= {float(r["value"]), float(r["rank"])}
        if "share_pct" in r:
            allowed |= {float(r["share_pct"]), float(round(r["share_pct"]))}
        allowed |= numbers(" ".join(r["group"].values()))
    for f in result["filters"]:
        allowed |= numbers(" ".join(f["values"]))
    return numbers(text) <= allowed


UNSUPPORTED = {
    "rate": (
        "I can't calculate that rate. The records count one category without the overall total for each area, so there "
        "is nothing to divide by. I can compare the counts between areas instead."
    ),
    "forecast": (
        "I can't predict that. The records describe a single point in time with no dates, so there is no trend to "
        "project. I can show the current figures instead."
    ),
    "recommendation": (
        "I can't recommend an action from this data. That would need goals, costs and needs that the knowledge graph "
        "doesn't hold. I can rank areas by the recorded figures to support your own decision."
    ),
}


def follow_ups(result: dict[str, Any], catalog: dict[str, Any]) -> list[str]:
    """Questions this engine can answer about the same dataset."""
    entry = next((d for d in catalog["datasets"] if d["dataset"] == result["dataset"]), None)
    label = result["measure_label"].lower()
    out = []
    for lv in entry["levels"] if entry else []:
        if lv["level"] not in result["group_by"] and 1 < lv["members"] <= 1000:
            out.append(f"What is the total {label} by {lv['meaning']}?")
    return out[:3]


# Cheap gate so ordinary lookups don't pay for an extra model call. A miss only means the
# question gets the normal search-grounded answer.
ANALYTIC_RE = re.compile(
    r"\b(how many|how much|total|sum|count|number of|average|mean|most|least|fewest|highest|lowest|largest|"
    r"smallest|biggest|top|bottom|rank\w*|compar\w*|versus|vs|more than|less than|share|percent\w*|proportion|"
    r"rate|ratio|distribution|breakdown|by (?:division|district|upazila|union|residence)|per (?:division|district|"
    r"upazila|union)|predict\w*|forecast\w*|project(?:ed|ion)s?|will|recommend\w*|should|prioriti\w*)\b"
    r"|কত|মোট|সবচেয়ে|সর্বোচ্চ|সর্বনিম্ন|তুলনা|গড়|শতাংশ",
    re.IGNORECASE,
)


def looks_analytical(text: str) -> bool:
    return bool(ANALYTIC_RE.search(text))
