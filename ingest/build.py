"""Run one dataset config from raw files to data/kg/datasets/<name>/."""

from __future__ import annotations

import json
import re
import shutil
import tomllib
from collections import deque
from concurrent.futures import Future, ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import httpx

from ingest.claims import Ask, add_claims
from ingest.documents import Page, add_document, parse_document
from ingest.graph import (
    DCT,
    EV,
    GEO,
    KG,
    Lit,
    Review,
    file_sha256,
    lower_camel,
    slug,
    write_evidence_vocabulary,
)
from ingest.images import add_image
from ingest.maps import Areas, build_map
from ingest.resolve import Gazetteer, Resolver
from ingest.tables import build_table
from ingest.vision import Vision

MANIFEST = "build.json"
SECTIONS = {"name", "title", "tables", "maps", "documents", "images", "mentions", "claims"}


class BuildError(ValueError):
    pass


def load_config(path: Path) -> dict[str, Any]:
    with open(path, "rb") as fh:
        config = tomllib.load(fh)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", str(config.get("name", ""))):
        raise BuildError("'name' must use lowercase letters, digits and hyphens.")
    if unknown := set(config) - SECTIONS:
        raise BuildError(f"Unknown settings: {sorted(unknown)}")
    names = [s.get("name") for s in [*config.get("tables", []), *config.get("maps", [])]]
    if None in names or len({slug(str(n)).lower() for n in names}) != len(names):
        raise BuildError("Every table and map needs its own 'name'.")
    return config


def _files(root: Path, patterns: list[dict[str, Any]], seen: dict[str, str], review: Review) -> Iterator[tuple[Path, str, dict]]:
    for spec in patterns:
        matches = [p for p in sorted(root.glob(spec["path"])) if p.is_file()]
        if not matches:
            review.add("no_files", spec["path"], "The pattern matches no files")
        for path in matches:
            rel = path.relative_to(root).as_posix()
            sha = file_sha256(path)
            if sha in seen:
                if seen[sha] != rel:
                    review.add("duplicate_file", rel, f"Same content as {seen[sha]}; left out")
                continue
            seen[sha] = rel
            yield path, rel, spec


def _parse_all(files: Iterator[tuple[Path, str, dict]], jobs: int) -> Iterator[tuple[Path, str, dict, list[Page] | Exception]]:
    """Parse in worker processes, holding only a few parsed documents in memory at once."""

    def result(future: Future) -> list[Page] | Exception:
        try:
            return future.result()
        except Exception as exc:
            return exc

    with ProcessPoolExecutor(jobs) as pool:
        waiting: deque = deque()
        for path, rel, spec in files:
            waiting.append((path, rel, spec, pool.submit(parse_document, path)))
            if len(waiting) >= jobs * 2:
                path, rel, spec, future = waiting.popleft()
                yield path, rel, spec, result(future)
        for path, rel, spec, future in waiting:
            yield path, rel, spec, result(future)


def _stop_if_model_is_down(exc: Exception) -> None:
    """Stop instead of replacing a good build with one that lost every scan. Answers so far are cached."""
    missing_model = isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404
    if isinstance(exc, httpx.TransportError) or missing_model:
        raise BuildError(f"The model server or model is unavailable: {exc}") from exc


def build(
    config_path: Path,
    kg_dir: Path,
    db_path: Path | None,
    *,
    vision: Vision | None = None,
    ask: Ask | None = None,
    jobs: int = 2,
) -> dict[str, Any]:
    config = load_config(config_path)
    root, name = config_path.resolve().parent, config["name"]
    target = kg_dir / "datasets" / name
    if target.exists() and not (target / MANIFEST).exists():
        raise BuildError(f"{target} was not made by this tool, so it is not replaced. Choose another 'name'.")
    if config.get("claims") and ask is None:
        raise BuildError("The config has [claims]; run with --claims-model.")

    # Outside kg_dir, so that a stopped build is never indexed.
    staging = kg_dir.parent / f".build-{name}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    media = kg_dir.parent / "media" / name
    kg, review, areas, resolver = KG(name), Review(), Areas(), Resolver(db_path)
    counts: dict[str, int] = {}
    triples = 0
    seen: dict[str, str] = {}

    def source_file(spec: dict[str, Any]) -> str | None:
        if "path" not in spec:
            return None
        path = root / spec["path"]
        return kg.entity("abox/sources.ttl", kg.abox("sources", slug(spec["path"])), EV + "SourceFile", path.name,
                         (EV + "fileName", Lit(spec["path"])), (EV + "sha256", Lit(file_sha256(path))))

    for spec in config.get("tables", []):
        counts[f"table {spec['name']}"] = build_table(kg, spec, root, resolver, review, source_file(spec))
    placed = []
    for spec in config.get("maps", []):
        features = build_map(kg, spec, root, resolver, review, areas, source_file(spec))
        counts[f"map {spec['name']}"] = len(features)
        placed += [(f"abox/{iri.split('/abox/')[1].split('#')[0]}.ttl", iri, layer, point) for iri, layer, point in features]
    for file, iri, layer, point in placed:
        kg.add(file, iri, *((GEO + "sfWithin", area) for area in areas.containing(point, skip_layer=layer)))

    for path, rel, spec in _files(root, config.get("images", []), seen, review):
        try:
            add_image(kg, path, rel, spec, areas, vision, review)
            counts["images"] = counts.get("images", 0) + 1
        except (OSError, ValueError, SyntaxError, httpx.HTTPError) as exc:
            _stop_if_model_is_down(exc)
            review.add("failed_file", rel, f"{type(exc).__name__}: {exc}")

    gazetteer = None
    if "mentions" in config:
        spec = config["mentions"]
        gazetteer = Gazetteer([resolver.members(m, spec.get("aliases")) for m in spec["members"]], spec.get("min_length", 4))
    relations: dict[str, str] = config.get("claims", {}).get("relations", {})
    for relation, meaning in relations.items():
        kg.add("tbox.ttl", kg.define_property(lower_camel(relation), relation, link=True), (DCT + "description", Lit(meaning)))


    if config.get("documents"):
        files = _files(root, config["documents"], seen, review)
        for path, rel, spec, pages in _parse_all(files, jobs):
            # One small graph per document: a failure leaves nothing behind, and memory stays flat.
            part = KG(name)
            try:
                if isinstance(pages, Exception):
                    raise pages
                found = add_document(part, path, rel, spec.get("title", path.stem.replace("_", " ")), pages,
                                     gazetteer, vision, media, review)
                if relations and ask:
                    for passage in found:
                        added = add_claims(part, f"abox/claims/{slug(rel)}.ttl", passage, relations, ask, review)
                        counts["claims"] = counts.get("claims", 0) + added
            except Exception as exc:  # one broken file must not stop the batch
                _stop_if_model_is_down(exc)
                review.add("failed_file", rel, f"{type(exc).__name__}: {exc}")
                continue
            triples += part.write(staging)
            counts["documents"] = counts.get("documents", 0) + 1
            counts["passages"] = counts.get("passages", 0) + len(found)

    dangling = kg.dangling()
    for subject, predicate, obj in dangling:
        review.add("missing_target", subject, f"Link to {obj}, which does not exist; link left out")
        for subjects in kg.files.values():
            subjects.get(subject, {}).pop((predicate, obj), None)
    triples += kg.write(staging)
    if not triples:
        shutil.rmtree(staging)
        raise BuildError(f"Nothing was built. Review: {review.counts()}")

    report = {
        "dataset": name,
        "title": config.get("title", name),
        "built_at": datetime.now(timezone.utc).isoformat(),
        "triples": triples,
        "counts": counts,
        "vision_model": vision.model if vision else None,
        "review_counts": review.counts(),
        "review": review.items,
    }
    (staging / MANIFEST).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        previous = kg_dir.parent / f".previous-{name}"
        shutil.rmtree(previous, ignore_errors=True)
        target.rename(previous)
        staging.rename(target)
        shutil.rmtree(previous)
    else:
        staging.rename(target)
    write_evidence_vocabulary(kg_dir)
    return report
