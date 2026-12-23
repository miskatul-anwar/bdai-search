"""Deterministic analytics over the KG's qb:Observation records.

The language model never sees raw records and never writes a query. It picks an AnalyticsPlan
(dataset, measure, grouping, filters), which is validated against the catalog here and computed
in plain Python. Every figure in an answer therefore comes from this module.
"""

from __future__ import annotations

import difflib
import re
import sqlite3
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
RDFS_LABEL = "http://www.w3.org/2000/01/rdf-schema#label"
QB_DATASET = "http://purl.org/linked-data/cube#dataSet"
QB_MEASURE = "http://purl.org/linked-data/cube#MeasureProperty"
QB4O_MEMBER_OF = "http://purl.org/qb4olap/cubes#memberOf"

MAX_ROWS = 50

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
    # (member IRI per base level, value per measure)
    rows: list[tuple[dict[str, str], dict[str, float]]] = field(default_factory=list)
    levels: dict[str, str] = field(default_factory=dict)  # reachable level -> base level


def _local(iri: str) -> str:
    return re.split(r"[#/]", iri)[-1]


def _number(raw: str) -> float | None:
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value == value and abs(value) != float("inf") else None


def _clean(value: float) -> int | float:
    return int(value) if float(value).is_integer() else round(value, 2)


def fmt(value: int | float) -> str:
    return f"{value:,}"


def level_name(level: str) -> str:
    return LEVEL_NAMES.get(level) or re.sub(r"(?<=[a-z])(?=[A-Z])", " ", level).lower()


def normalize_name(raw: str) -> str:
    words = re.sub(r"[\W_]+", " ", raw.casefold()).split()
    kept = [w for w in words if w not in ADMIN_WORDS] or words
    return " ".join(SPELLINGS.get(w, w) for w in kept)


class AnalyticsEngine:
    """Loads observations into memory once and reloads them when the KG database changes."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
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

    def _current_signature(self) -> tuple[Any, ...]:
        sig: list[Any] = []
        for path in (self._db_path, Path(f"{self._db_path}-wal")):
            try:
                st = path.stat()
                # An empty WAL holds no changes; opening the database may create one.
                sig.append((st.st_mtime_ns, st.st_size) if st.st_size else None)
            except FileNotFoundError:
                sig.append(None)
        return tuple(sig)

    def ensure_loaded(self) -> None:
        with self._lock:
            if not self._db_path.exists():
                raise AnalyticsError("The knowledge graph index has not been built yet.")
            sig = self._current_signature()
            if sig != self._signature:
                self._load()
                self._signature = sig

    def _load(self) -> None:
        conn = sqlite3.connect(f"file:{self._db_path.resolve()}?mode=ro", uri=True)
        try:
            kinds = dict(
                conn.execute(
                    "SELECT iri, kind FROM entities WHERE kind IN "
                    "('Observation', 'LevelMember', 'Dataset')"
                )
            )
            facts: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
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
        finally:
            conn.close()

        measures = {iri: labels.get(iri, _local(iri)) for iri in measure_iris}

        members: dict[str, _Member] = {}
        for iri, kind in kinds.items():
            if kind == "LevelMember":
                level = next((_local(o) for p, o, _ in facts[iri] if p == QB4O_MEMBER_OF), "")
                if level:
                    named = [o for p, o, lit in facts[iri] if lit and (p == RDFS_LABEL or p.endswith("Name"))]
                    code = _local(iri)
                    members[iri] = _Member(iri, code, level, (named[0].strip() if named else "") or f"code {code}")
        for m in members.values():
            m.parents = [o for p, o, lit in facts[m.iri] if not lit and p != QB4O_MEMBER_OF and "#in" in p]

        cubes: dict[str, _Cube] = {}
        for iri, kind in kinds.items():
            if kind != "Observation":
                continue
            ds = next((o for p, o, _ in facts[iri] if p == QB_DATASET), None)
            if ds is None:
                continue
            dims: dict[str, str] = {}
            values: dict[str, float] = {}
            cube = cubes.setdefault(ds, _Cube(_local(ds), ds))
            for p, o, lit in facts[iri]:
                if p in measures:
                    num = _number(o)
                    if num is not None:
                        values[_local(p)] = num
                        cube.measures[_local(p)] = measures[p]
                elif not lit and p not in (RDF_TYPE, QB_DATASET):
                    dims[_local(p)] = o
            if values:
                cube.rows.append((dims, values))

        self._members = members
        self._by_code = {(self._namespace(m.iri), m.code): m for m in members.values()}
        self._ancestors = {}
        self._placed_by_code = set()
        self._level_cache = {}
        self._cubes = {c.name: c for c in cubes.values() if c.rows}
        for cube in self._cubes.values():
            for base in {d for dims, _ in cube.rows for d in dims}:
                cube.levels[base] = base
                for iri in {dims[base] for dims, _ in cube.rows if base in dims}:
                    for level in self._rollup(iri):
                        cube.levels.setdefault(level, base)
        self._empty_datasets = sorted(
            _local(i) for i, k in kinds.items() if k == "Dataset" and _local(i) not in self._cubes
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

    def _member_at(self, dims: dict[str, str], level: str, base: str) -> str | None:
        iri = dims.get(base)
        if iri is None:
            return None
        return iri if level == base else self._rollup(iri).get(level)

    # --- catalog ---

    def _level_members(self, cube: _Cube, level: str) -> set[str]:
        cached = self._level_cache.get((cube.name, level))
        if cached is not None:
            return cached
        base = cube.levels[level]
        found = {
            m
            for iri in {dims[base] for dims, _ in cube.rows if base in dims}
            if (m := iri if level == base else self._rollup(iri).get(level))
        }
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
                    "records": len(cube.rows),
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
        for dims, values in cube.rows:
            if measure not in values:
                continue
            if any(self._member_at(dims, lv, cube.levels[lv]) not in ok for lv, ok, _ in filters):
                continue
            key = tuple(self._member_at(dims, g, cube.levels[g]) for g in groups)
            sums[key] += values[measure]
            counts[key] += 1
            by_code += any(dims.get(b) in self._placed_by_code for b in rolled_up)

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
