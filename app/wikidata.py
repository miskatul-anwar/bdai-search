"""Async Wikidata API client with in-memory TTL cache and graceful degradation."""

from __future__ import annotations

import hashlib
import time
import urllib.parse
from typing import Any

import httpx

WIKIDATA_API = "https://www.wikidata.org/w/api.php"
USER_AGENT = "EntityTorch/0.1 (BIKE-CSECU Research; https://bike-csecu.com)"


def commons_thumb_url(filename: str, width: int = 320) -> str:
    clean = filename.replace(" ", "_")
    digest = hashlib.md5(clean.encode("utf-8")).hexdigest()
    encoded = urllib.parse.quote(clean)
    return f"https://upload.wikimedia.org/wikipedia/commons/thumb/{digest[0]}/{digest[:2]}/{encoded}/{width}px-{encoded}"


class WikidataClient:
    def __init__(self, ttl_seconds: float = 600.0, max_cache: int = 256) -> None:
        self._ttl = ttl_seconds
        self._max_cache = max_cache
        self._search_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._entity_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}

    def _prune(self, cache: dict[str, Any]) -> None:
        if len(cache) <= self._max_cache:
            return
        oldest = sorted(cache.items(), key=lambda kv: kv[1][0])[: len(cache) // 4]
        for k, _ in oldest:
            cache.pop(k, None)

    async def search_entities(self, query: str, limit: int = 6) -> list[dict[str, Any]]:
        q = query.strip()
        if not q or q.startswith("http://") or q.startswith("https://"):
            return []
        cache_key = f"{q.lower()}:{limit}"
        now = time.monotonic()
        cached = self._search_cache.get(cache_key)
        if cached and now - cached[0] < self._ttl:
            return cached[1]

        params = {
            "action": "wbsearchentities",
            "format": "json",
            "language": "en",
            "uselang": "en",
            "limit": str(limit),
            "search": q,
        }
        try:
            async with httpx.AsyncClient(timeout=6.0, headers={"User-Agent": USER_AGENT}) as client:
                resp = await client.get(WIKIDATA_API, params=params)
                resp.raise_for_status()
                payload = resp.json()
            results = [
                {
                    "id": item.get("id", ""),
                    "label": item.get("label", ""),
                    "description": item.get("description", ""),
                    "url": item.get("concepturi") or f"https://www.wikidata.org/wiki/{item.get('id', '')}",
                    "aliases": item.get("aliases", []),
                }
                for item in payload.get("search", [])
                if item.get("id")
            ]
            self._search_cache[cache_key] = (now, results)
            self._prune(self._search_cache)
            return results
        except Exception:
            return []

    async def get_entity_summary(self, qid: str) -> dict[str, Any] | None:
        q = qid.strip().upper()
        if not q.startswith("Q"):
            return None
        now = time.monotonic()
        cached = self._entity_cache.get(q)
        if cached and now - cached[0] < self._ttl:
            return cached[1]

        params = {
            "action": "wbgetentities",
            "format": "json",
            "ids": q,
            "languages": "en",
            "props": "labels|descriptions|aliases|claims|sitelinks",
        }
        try:
            async with httpx.AsyncClient(timeout=6.0, headers={"User-Agent": USER_AGENT}) as client:
                resp = await client.get(WIKIDATA_API, params=params)
                resp.raise_for_status()
                payload = resp.json()
            ent = payload.get("entities", {}).get(q)
            if not ent or "missing" in ent:
                return None

            label = ent.get("labels", {}).get("en", {}).get("value", q)
            description = ent.get("descriptions", {}).get("en", {}).get("value", "")
            aliases = [a.get("value", "") for a in ent.get("aliases", {}).get("en", [])[:6] if a.get("value")]
            enwiki = ent.get("sitelinks", {}).get("enwiki", {}).get("title")
            wikipedia_url = (
                f"https://en.wikipedia.org/wiki/{urllib.parse.quote(enwiki.replace(' ', '_'))}"
                if enwiki
                else None
            )

            image_filename: str | None = None
            image_url: str | None = None
            p18 = ent.get("claims", {}).get("P18", [])
            if p18:
                mainsnak = p18[0].get("mainsnak", {})
                datavalue = mainsnak.get("datavalue", {})
                fname = datavalue.get("value")
                if isinstance(fname, str) and fname:
                    image_filename = fname
                    image_url = f"/api/wikidata/thumb?file={urllib.parse.quote(fname, safe='')}"

            summary = {
                "id": q,
                "label": label,
                "description": description,
                "aliases": aliases,
                "url": f"https://www.wikidata.org/wiki/{q}",
                "wikipedia_url": wikipedia_url,
                "image_filename": image_filename,
                "image_url": image_url,
            }
            self._entity_cache[q] = (now, summary)
            self._prune(self._entity_cache)
            return summary
        except Exception:
            return None
