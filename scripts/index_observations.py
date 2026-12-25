#!/usr/bin/env python3
"""Load dataset records from Turtle files into the compact store that calculations use.

    uv run python scripts/index_observations.py                   # every downloaded dataset
    uv run python scripts/index_observations.py PopByAdm5ResSex   # add or replace just this one

The main index is only read, for the measure definitions. The store is built in a temporary file
and swapped in at the end, so a failed run changes nothing.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.analytics import QB_MEASURE, AnalyticsEngine  # noqa: E402
from app.config import settings  # noqa: E402
from app.observations import RDF_TYPE, LoadReport, create_schema, load_dataset  # noqa: E402
from scripts.index_kg import PUBLIC_IRI_BASE, SOURCE_IRI_BASE, iter_turtle_blocks, make_rebaser  # noqa: E402


def dataset_files(data_dir: Path, names: list[str]) -> list[Path]:
    files = sorted(data_dir.glob("datasets/*/abox/*.ttl"))
    unknown = set(names) - {f.stem for f in files}
    if unknown:
        raise SystemExit(f"Not downloaded: {', '.join(sorted(unknown))}. Available: {', '.join(f.stem for f in files)}")
    return [f for f in files if not names or f.stem in names]


def measure_iris(db_path: Path) -> set[str]:
    with closing(sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)) as conn:
        return {
            r[0]
            for r in conn.execute("SELECT subject FROM triples WHERE object = ? AND predicate = ?", (QB_MEASURE, RDF_TYPE))
        }


def describe(report: LoadReport) -> str:
    parts = [f"{report.records:,} records"]
    parts += [f"{n:,} without {dim}" for dim, n in report.missing.items()]
    if report.repeated:
        parts.append(f"{report.repeated:,} repeated in the file")
    if report.without_figure:
        parts.append(f"{report.without_figure:,} without a figure")
    if report.several_values:
        parts.append(f"{report.several_values:,} with several values for one figure (total or last one kept)")
    if report.moved:
        parts.append(f"{report.moved:,} moved to the right district")
    if report.moved_twice:
        parts.append(f"{report.moved_twice:,} left out: the same record is also there under the right district")
    if report.conflicts:
        parts.append(f"{report.conflicts:,} conflicting values (last one kept)")
    parts += [f"{n:,} ignored values of {p}" for p, n in report.ignored.items()]
    parts += [f"{m} repeats the same total for every {dim}, so it is left out of calculations" for m, dim in report.repeats.items()]
    return "; ".join(parts)


def build(files: list[Path], data_dir: Path, db_path: Path, out: Path, keep: bool, iri_base: str) -> list[LoadReport]:
    """Load `files` into `out`; with `keep`, datasets already there stay."""
    rebase = make_rebaser(SOURCE_IRI_BASE, iri_base)
    measures = measure_iris(db_path)
    if not measures:
        raise SystemExit(f"{db_path} defines no measures. Index the schema first with scripts/index_kg.py.")
    tmp = out.with_name(out.name + ".tmp")
    tmp.unlink(missing_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    if keep and out.exists():
        shutil.copyfile(out, tmp)
    reports = []
    try:
        with closing(sqlite3.connect(tmp)) as conn:
            create_schema(conn)
            for path in files:
                t0 = time.perf_counter()
                records = (
                    (rebase(s), [(rebase(p), o if lit else rebase(o), lit) for p, o, lit in triples])
                    for s, triples in iter_turtle_blocks(path)
                )
                report = load_dataset(conn, records, measures, path.relative_to(data_dir).as_posix())
                conn.commit()
                reports.append(report)
                print(f"{path.stem}: {describe(report)} ({time.perf_counter() - t0:.0f}s)", flush=True)
            conn.execute("VACUUM")
        replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return reports


def replace(tmp: Path, out: Path) -> None:
    # On Windows the swap fails while the running app is reading the old file; it only does so briefly.
    for attempt in range(20):
        try:
            tmp.replace(out)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.5)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("datasets", nargs="*", help="Dataset names (default: all downloaded, rebuilding the store)")
    parser.add_argument("--data-dir", type=Path, default=settings.kg_data_dir)
    parser.add_argument("--db", type=Path, default=settings.db_path, help="Main index")
    parser.add_argument("--out", type=Path, default=settings.observations_path)
    parser.add_argument("--iri-base", default=os.getenv("KG_PUBLIC_IRI_BASE", PUBLIC_IRI_BASE))
    args = parser.parse_args()
    files = dataset_files(args.data_dir, args.datasets)
    if not files:
        raise SystemExit(f"No dataset files under {args.data_dir}")
    build(files, args.data_dir, args.db, args.out, bool(args.datasets), args.iri_base)
    AnalyticsEngine(args.db, args.out).ensure_loaded()  # also saves the area hierarchy for fast restarts
    print(f"{args.out}: {args.out.stat().st_size / 2**20:.1f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
