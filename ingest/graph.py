"""IRIs, Turtle output and the review list shared by every reader."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scripts.index_kg import RDF_TYPE, RDFS_LABEL, SOURCE_IRI_BASE

RDFS = "http://www.w3.org/2000/01/rdf-schema#"
OWL = "http://www.w3.org/2002/07/owl#"
XSD = "http://www.w3.org/2001/XMLSchema#"
QB = "http://purl.org/linked-data/cube#"
QB4O = "http://purl.org/qb4olap/cubes#"
DCT = "http://purl.org/dc/terms/"
PROV = "http://www.w3.org/ns/prov#"
GEO = "http://www.opengis.net/ont/geosparql#"
EV = SOURCE_IRI_BASE + "vocabulary/evidence/tbox#"


@dataclass(frozen=True)
class Lit:
    value: str
    datatype: str | None = None
    lang: str | None = None


_ESCAPES = str.maketrans({"\\": "\\\\", '"': '\\"', "'": "\\'", "\n": "\\n", "\r": "\\r", "\t": "\\t"})
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_BAD_IRI = re.compile(r"[\s<>\"{}|\\^`]")


def _term(term: str | Lit) -> str:
    if isinstance(term, Lit):
        # Quotes are always escaped: the streaming indexer counts ''' and \"\"\" per line.
        text = '"' + _CONTROL.sub("", term.value).translate(_ESCAPES) + '"'
        if term.lang:
            return f"{text}@{term.lang}"
        return f"{text}^^<{term.datatype}>" if term.datatype else text
    if _BAD_IRI.search(term) or ":" not in term:
        raise ValueError(f"Not a usable IRI: {term!r}")
    return f"<{term}>"


def digest(*parts: Any, size: int = 12) -> str:
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).hexdigest()[:size]


def file_sha256(path: Path) -> str:
    with open(path, "rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def slug(text: str) -> str:
    """ASCII IRI fragment. Adds a hash when characters were lost, so Bangla names stay distinct."""
    text = str(text).strip()
    clean = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")
    if clean == text or (clean and re.fullmatch(r"[\x00-\x7f]*", text) and re.sub(r"[\s_-]+", "-", text) == clean):
        return clean
    return f"{clean[:60]}-{digest(text, size=8)}".strip("-")


def camel(text: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", text)
    name = "".join(w[:1].upper() + w[1:] for w in words)
    if not name or not text.isascii():
        name += "T" + digest(text, size=8)
    return name if name[0].isalpha() else "T" + name


def lower_camel(text: str) -> str:
    """Property names start in lowercase, so they cannot clash with a class or dataset."""
    name = camel(text)
    return name[0].lower() + name[1:]


@dataclass
class Review:
    """Everything the build could not decide. Nothing here is guessed or silently dropped."""

    items: list[dict[str, Any]] = field(default_factory=list)

    def add(self, code: str, source: str, message: str, **detail: Any) -> None:
        self.items.append({"code": code, "source": source, "message": message, **detail})

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for item in self.items:
            out[item["code"]] = out.get(item["code"], 0) + 1
        return dict(sorted(out.items()))


class KG:
    """Triples grouped by output file, then subject. `write` streams them out as Turtle."""

    def __init__(self, dataset: str) -> None:
        self.dataset = dataset
        self.base = f"{SOURCE_IRI_BASE}datasets/{dataset}/"
        self.files: dict[str, dict[str, dict[tuple[str, str | Lit], None]]] = {}

    def tbox(self, name: str) -> str:
        return f"{self.base}tbox#{name}"

    def abox(self, group: str, name: str) -> str:
        return f"{self.base}abox/{group}#{name}"

    def add(self, file: str, subject: str, *pairs: tuple[str, str | Lit | None]) -> None:
        triples = self.files.setdefault(file, {}).setdefault(subject, {})
        for predicate, obj in pairs:
            if obj is not None and obj != "":
                triples[(predicate, obj)] = None

    def entity(self, file: str, iri: str, rdf_type: str, label: str, *pairs: tuple[str, str | Lit | None]) -> str:
        known = self.files.get(file, {}).get(iri, {})
        types = {o for p, o in known if p == RDF_TYPE}
        if types and rdf_type not in types:
            raise ValueError(f"Two different things are both named {iri}. Rename one in the config.")
        self.add(file, iri, (RDF_TYPE, rdf_type), (RDFS_LABEL, Lit(label)), *pairs)
        return iri

    def define_class(self, name: str, label: str) -> str:
        return self.entity("tbox.ttl", self.tbox(name), OWL + "Class", label)

    def define_property(self, name: str, label: str, *, link: bool = False) -> str:
        kind = "ObjectProperty" if link else "DatatypeProperty"
        return self.entity("tbox.ttl", self.tbox(name), OWL + kind, label)

    @property
    def subjects(self) -> set[str]:
        return {s for subjects in self.files.values() for s in subjects}

    def dangling(self) -> list[tuple[str, str, str]]:
        """Links to this dataset's own IRIs that nothing defines."""
        known = self.subjects
        return [
            (s, p, o)
            for subjects in self.files.values()
            for s, triples in subjects.items()
            for p, o in triples
            if isinstance(o, str) and o.startswith(self.base) and o not in known
        ]

    def write(self, root: Path) -> int:
        count = 0
        for rel, subjects in self.files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                for subject, triples in subjects.items():
                    if not triples:
                        continue
                    lines = [f"  {_term(p)} {_term(o)}" for p, o in triples]
                    fh.write(f"{_term(subject)}\n" + " ;\n".join(lines) + " .\n\n")
                    count += len(lines)
        return count


EVIDENCE_TERMS = {
    "Class": {
        "SourceFile": "Source file",
        "Passage": "Text passage",
        "Figure": "Figure",
        "Photo": "Photo",
        "ExtractedClaim": "Extracted claim",
    },
    "DatatypeProperty": {
        "text": "Passage text",
        "page": "Page number",
        "fileName": "File name",
        "sha256": "SHA-256 of the source file",
        "extractionMethod": "Extraction method",
        "caption": "Caption",
        "description": "Generated description",
        "takenAt": "Taken at",
        "latitude": "Latitude",
        "longitude": "Longitude",
        "areaKm2": "Area in square kilometres",
        "quote": "Supporting quote",
        "reviewStatus": "Review status",
    },
    "ObjectProperty": {
        "mentions": "Mentions",
        "claimSubject": "Claim subject",
        "claimPredicate": "Claim relation",
        "claimObject": "Claim object",
    },
}


def write_evidence_vocabulary(kg_dir: Path) -> None:
    vocab = KG("evidence")
    for kind, terms in EVIDENCE_TERMS.items():
        for name, label in terms.items():
            vocab.entity("tbox.ttl", EV + name, OWL + kind, label)
    vocab.write(kg_dir / "vocabulary" / "evidence")
