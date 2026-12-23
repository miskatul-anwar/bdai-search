"""Match names to entities that already exist in the KG index. Never guesses."""

from __future__ import annotations

import difflib
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from scripts.index_kg import PUBLIC_IRI_BASE, SOURCE_IRI_BASE, make_rebaser

MEMBER_OF = "http://purl.org/qb4olap/cubes#memberOf"
_LABEL_PREDICATES = re.compile(r"(label|name|title)$", re.IGNORECASE)
_to_public = make_rebaser(SOURCE_IRI_BASE, PUBLIC_IRI_BASE)
_to_source = make_rebaser(PUBLIC_IRI_BASE, SOURCE_IRI_BASE)


def normalize(text: str) -> str:
    """Casefold and drop punctuation, keeping letters, digits and combining marks of any script."""
    text = unicodedata.normalize("NFC", str(text)).casefold()
    return " ".join("".join(c if unicodedata.category(c)[0] in "LNM" else " " for c in text).split())


@dataclass
class Match:
    iri: str | None
    reason: str = ""
    suggestions: list[str] = field(default_factory=list)


@dataclass
class Members:
    """One set of existing members, e.g. 'dimensions/geography/abox/ADM2'."""

    path: str
    level: str | None
    names: dict[str, set[str]]
    links: dict[str, set[str]]
    aliases: dict[str, str] = field(default_factory=dict)

    def match(self, value: str, parent: str | None = None) -> Match:
        key = normalize(value)
        key = self.aliases.get(key, key)
        found = self.names.get(key, set())
        if parent is not None:
            found = {iri for iri in found if parent in self.links.get(iri, ())}
        if len(found) == 1:
            return Match(next(iter(found)))
        if found:
            return Match(None, "ambiguous", sorted(found)[:5])
        return Match(None, "not found", difflib.get_close_matches(key, self.names, n=3, cutoff=0.75))


class Resolver:
    def __init__(self, db_path: Path | None) -> None:
        self.db_path = db_path
        self._cache: dict[str, Members] = {}

    def members(self, path: str, aliases: dict[str, str] | None = None) -> Members:
        if path not in self._cache:
            self._cache[path] = self._load(path.strip("/"))
        base = self._cache[path]
        extra = {normalize(k): normalize(v) for k, v in (aliases or {}).items()}
        return Members(base.path, base.level, base.names, base.links, extra)

    def _load(self, path: str) -> Members:
        if self.db_path is None or not self.db_path.exists():
            raise FileNotFoundError(f"Linking to '{path}' needs the KG index. Run scripts/index_kg.py first.")
        lower = _to_public(f"{SOURCE_IRI_BASE}{path}#")
        conn = sqlite3.connect(f"file:{self.db_path.resolve()}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "SELECT subject, predicate, object, is_literal FROM triples WHERE subject >= ? AND subject < ?",
                (lower, lower[:-1] + "$"),  # '$' follows '#', so this is an indexed prefix scan
            ).fetchall()
        finally:
            conn.close()
        if not rows:
            raise LookupError(f"The KG index has no members under '{path}'.")
        names: dict[str, set[str]] = {}
        links: dict[str, set[str]] = {}
        levels: set[str] = set()
        for subject, predicate, obj, is_literal in rows:
            iri = _to_source(subject)
            if is_literal:
                if _LABEL_PREDICATES.search(predicate) and normalize(obj):
                    names.setdefault(normalize(obj), set()).add(iri)
            else:
                links.setdefault(iri, set()).add(_to_source(obj))
                if predicate == MEMBER_OF:
                    levels.add(_to_source(obj))
        return Members(path, next(iter(levels)) if len(levels) == 1 else None, names, links)


class Gazetteer:
    """Finds unambiguous member names inside running text, longest name first."""

    def __init__(self, sets: list[Members], min_length: int = 4) -> None:
        names: dict[str, set[str]] = {}
        for members in sets:
            for name, iris in members.names.items():
                names.setdefault(name, set()).update(iris)
            for alias, target in members.aliases.items():
                names.setdefault(alias, set()).update(members.names.get(target, ()))
        usable = {n: i for n, i in names.items() if len(n) >= min_length and not n.isdigit()}
        self.ambiguous = {n for n, iris in usable.items() if len(iris) > 1}
        self.names = {n: next(iter(iris)) for n, iris in usable.items() if len(iris) == 1}
        self._longest = max((len(n.split()) for n in usable), default=0)

    def find(self, text: str) -> tuple[dict[str, str], set[str]]:
        """Return ({name: iri}, {ambiguous names seen})."""
        words = normalize(text).split()
        found: dict[str, str] = {}
        unclear: set[str] = set()
        i = 0
        while i < len(words):
            for size in range(min(self._longest, len(words) - i), 0, -1):
                phrase = " ".join(words[i : i + size])
                if phrase in self.names or phrase in self.ambiguous:
                    if phrase in self.names:
                        found[phrase] = self.names[phrase]
                    else:
                        unclear.add(phrase)
                    i += size
                    break
            else:
                i += 1
        return found, unclear
