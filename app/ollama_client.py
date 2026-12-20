"""Async HTTP client for the SSH-tunneled Ollama service (read-only model usage)."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from app.config import Settings
from app.tunnel import SSHOllamaTunnel

JSON_ARRAY_RE = re.compile(r"\[[\s\S]*\]")


class OllamaClient:
    """Proxies read/inference calls to the tunneled Ollama instance.

    Strictly complies with SERVER.md: never pulls, removes, creates, or stops models.
    """

    def __init__(self, cfg: Settings, tunnel: SSHOllamaTunnel) -> None:
        self._cfg = cfg
        self._tunnel = tunnel
        self._base_url = cfg.ollama_base_url

    def _model(self, model: str | None) -> str:
        return (model or "").strip() or self._cfg.ollama_model

    def _keep_alive(self, keep_alive: str | int | None) -> str | int:
        return self._cfg.ollama_keep_alive if keep_alive is None else keep_alive

    async def list_models(self) -> list[dict[str, Any]]:
        if not self._tunnel.ensure_connected():
            return []
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(f"{self._base_url}/api/tags")
            resp.raise_for_status()
            data = resp.json()
            return data.get("models", [])

    async def health(self) -> dict[str, Any]:
        status = self._tunnel.status()
        models: list[str] = []
        has_default = False
        if status["connected"]:
            try:
                raw_models = await self.list_models()
                models = [m.get("name", "") for m in raw_models if m.get("name")]
                has_default = self._cfg.ollama_model in models
            except Exception as exc:
                status["connected"] = False
                status["last_error"] = str(exc)
        status["model_count"] = len(models)
        status["default_model_available"] = has_default
        status["models"] = models
        return status

    async def generate(
        self,
        prompt: str,
        model: str | None = None,
        system: str | None = None,
        options: dict[str, Any] | None = None,
        keep_alive: str | int | None = None,
        think: bool | None = None,
        timeout: float = 60.0,
    ) -> dict[str, Any]:
        if not self._tunnel.ensure_connected():
            raise RuntimeError(self._tunnel.last_error or "SSH Ollama tunnel unavailable")
        payload: dict[str, Any] = {
            "model": self._model(model),
            "prompt": prompt,
            "stream": False,
            "keep_alive": self._keep_alive(keep_alive),
        }
        if system:
            payload["system"] = system
        if options:
            payload["options"] = options
        if think is not None:
            payload["think"] = think
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(f"{self._base_url}/api/generate", json=payload)
            if resp.status_code == 400 and "think" in payload:
                payload.pop("think", None)
                resp = await client.post(f"{self._base_url}/api/generate", json=payload)
            resp.raise_for_status()
            return resp.json()

    async def chat(
        self,
        messages: list[dict[str, str]],
        model: str | None = None,
        options: dict[str, Any] | None = None,
        keep_alive: str | int | None = None,
        think: bool | None = None,
        timeout: float = 60.0,
    ) -> dict[str, Any]:
        if not self._tunnel.ensure_connected():
            raise RuntimeError(self._tunnel.last_error or "SSH Ollama tunnel unavailable")
        payload: dict[str, Any] = {
            "model": self._model(model),
            "messages": messages,
            "stream": False,
            "keep_alive": self._keep_alive(keep_alive),
        }
        if options:
            payload["options"] = options
        if think is not None:
            payload["think"] = think
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(f"{self._base_url}/api/chat", json=payload)
            if resp.status_code == 400 and "think" in payload:
                payload.pop("think", None)
                resp = await client.post(f"{self._base_url}/api/chat", json=payload)
            resp.raise_for_status()
            return resp.json()

    async def unload(self, model: str | None = None) -> dict[str, Any]:
        if not self._tunnel.is_alive():
            return {"unloaded": False, "reason": "tunnel not connected"}
        target = self._model(model)
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    f"{self._base_url}/api/generate",
                    json={"model": target, "keep_alive": 0},
                )
                resp.raise_for_status()
            return {"unloaded": True, "model": target}
        except Exception as exc:
            return {"unloaded": False, "model": target, "reason": str(exc)}

    async def complete_query(
        self,
        prefix: str,
        matched_entities: list[dict[str, Any]],
        model: str | None = None,
    ) -> list[str]:
        if not prefix.strip() or not self._tunnel.is_alive():
            return []
        entity_hints = ", ".join(
            f"{e.get('label', e.get('local_name', ''))} ({e.get('kind', 'Entity')})"
            for e in matched_entities[:6]
        )
        prompt = (
            "You are an autocomplete engine for the BIKE-CSECU Bangladesh socioeconomic & geography knowledge graph.\n"
            f"User prefix: {prefix!r}\n"
            f"Matching KG entities: {entity_hints or 'none'}\n"
            "Return ONLY a JSON array of 4 short, useful search query completions (strings, 2-6 words each). "
            "No prose, no markdown fences."
        )
        try:
            data = await self.generate(
                prompt=prompt,
                model=model,
                options={"num_predict": 80, "temperature": 0.25},
                think=False,
                timeout=15.0,
            )
            raw = (data.get("response") or "").strip()
            suggestions = self._parse_suggestions(raw, prefix)
            return suggestions[:5]
        except Exception:
            return []

    @staticmethod
    def _parse_suggestions(raw: str, prefix: str) -> list[str]:
        match = JSON_ARRAY_RE.search(raw)
        if match:
            try:
                parsed = json.loads(match.group(0))
                if isinstance(parsed, list):
                    cleaned = [str(x).strip().strip('"').strip("'") for x in parsed if str(x).strip()]
                    return [c for c in cleaned if c.lower() != prefix.strip().lower() and len(c) <= 80]
            except json.JSONDecodeError:
                pass
        lines: list[str] = []
        for line in raw.splitlines():
            s = re.sub(r"^\s*[-*\d.)]+\s*", "", line).strip().strip('"').strip("'")
            if s and len(s) <= 80 and s.lower() != prefix.strip().lower():
                lines.append(s)
        return lines

    async def generate_overview(
        self,
        query: str,
        kg_results: list[dict[str, Any]],
        wikidata_results: list[dict[str, Any]],
        model: str | None = None,
    ) -> dict[str, Any]:
        kg_lines = []
        citations: list[dict[str, str]] = []
        for item in kg_results[:8]:
            iri = item.get("iri", "")
            label = item.get("label", item.get("local_name", ""))
            kind = item.get("kind", "Entity")
            src = item.get("source_file", "")
            snippets = "; ".join(item.get("snippets", [])[:4])
            kg_lines.append(f"- [{label}] ({kind}) IRI={iri} file={src}" + (f" | {snippets}" if snippets else ""))
            citations.append({"label": label, "iri": iri, "kind": kind})

        wd_lines = []
        for wd in wikidata_results[:4]:
            wd_lines.append(f"- {wd.get('label', '')} ({wd.get('id', '')}): {wd.get('description', '')}")

        system = (
            "You are Entity-Torch's grounded research assistant for the BIKE-CSECU Knowledge Graph "
            "(Bangladesh socioeconomic, demographic, and administrative geography RDF/QB4OLAP data) "
            "enriched with Wikidata. Write a crisp, factual 3-5 sentence overview directly answering "
            "the user's query using ONLY the provided context. Reference matched entity names plainly "
            "and never invent statistics or IRIs not in the context."
        )
        prompt = (
            f"Query: {query}\n\n"
            f"BIKE-CSECU KG Matches:\n{chr(10).join(kg_lines) if kg_lines else '(none)'}\n\n"
            f"Wikidata Matches:\n{chr(10).join(wd_lines) if wd_lines else '(none)'}\n\n"
            "Provide a clear, concise overview (no filler intro, no markdown headings):"
        )

        target_model = self._model(model)
        data = await self.generate(
            prompt=prompt,
            model=target_model,
            system=system,
            options={"num_predict": 240, "temperature": 0.2},
            think=False,
            timeout=90.0,
        )
        return {
            "query": query,
            "model": target_model,
            "text": (data.get("response") or "").strip(),
            "citations": citations,
            "total_duration_ms": round(data.get("total_duration", 0) / 1_000_000, 1) if data.get("total_duration") else None,
        }
