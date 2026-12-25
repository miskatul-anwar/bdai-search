"""Async HTTP client for the SSH-tunneled Ollama service (read-only model usage)."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from app.config import Settings
from app.tunnel import SSHOllamaTunnel

JSON_ARRAY_RE = re.compile(r"\[[\s\S]*\]")


def _seconds(keep_alive: str | int) -> float:
    """"2m" -> 120. A bare number is seconds; negative means forever."""
    if isinstance(keep_alive, str) and (parts := re.findall(r"(\d+(?:\.\d+)?)(ms|h|m|s)", keep_alive)):
        return sum(float(n) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600}[unit] for n, unit in parts)
    value = float(keep_alive)
    return value if value >= 0 else float("inf")


class OllamaClient:
    """Proxies read/inference calls to the tunneled Ollama instance.

    Strictly complies with SERVER.md: never pulls, removes, creates, or stops models.
    """

    def __init__(self, cfg: Settings, tunnel: SSHOllamaTunnel) -> None:
        self._cfg = cfg
        self._tunnel = tunnel
        self._base_url = cfg.ollama_base_url
        self._embed_cache: dict[str, list[float]] = {}
        self._max_embed_cache = 256
        # Models this app loaded itself -> when they lapse if nobody else uses them. See unload().
        self._loaded_by_us: dict[str, float] = {}

    def _model(self, model: str | None) -> str:
        return (model or "").strip() or self._cfg.ollama_model

    def _embed_model(self, model: str | None) -> str:
        return (model or "").strip() or self._cfg.ollama_embed_model

    def _keep_alive(self, keep_alive: str | int | None) -> str | int:
        return self._cfg.ollama_keep_alive if keep_alive is None else keep_alive

    async def _running(self, client: httpx.AsyncClient) -> dict[str, float]:
        """Loaded models -> seconds until they lapse, by the server's own clock."""
        resp = await client.get(f"{self._base_url}/api/ps", timeout=10.0)
        resp.raise_for_status()
        now = parsedate_to_datetime(resp.headers["Date"])
        return {
            m["name"]: (datetime.fromisoformat(m["expires_at"]) - now).total_seconds()
            for m in resp.json().get("models", [])
        }

    async def _post(self, client: httpx.AsyncClient, path: str, payload: dict[str, Any]) -> httpx.Response:
        """Send a request that uses a model, keeping track of whether we are the ones who loaded it."""
        model = payload["model"]
        if self._loaded_by_us.get(model, 0) < time.monotonic():
            self._loaded_by_us.pop(model, None)
            try:
                ours = model not in await self._running(client)
            except Exception:
                ours = False  # can't tell, so leave it to lapse by itself
        else:
            ours = True
        try:
            return await client.post(f"{self._base_url}{path}", json=payload)
        finally:
            if ours:
                self._loaded_by_us[model] = time.monotonic() + _seconds(payload["keep_alive"])

    async def embed(
        self,
        texts: str | list[str],
        model: str | None = None,
        keep_alive: str | int | None = None,
        timeout: float = 20.0,
    ) -> list[list[float]]:
        if not self._tunnel.ensure_connected():
            raise RuntimeError(self._tunnel.last_error or "SSH Ollama tunnel unavailable")
        inputs = [texts] if isinstance(texts, str) else texts
        payload: dict[str, Any] = {
            "model": self._embed_model(model),
            "input": inputs,
            "keep_alive": "1m" if keep_alive is None else keep_alive,
        }
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await self._post(client, "/api/embed", payload)
            resp.raise_for_status()
            data = resp.json()
            return data.get("embeddings", [])

    async def embed_query(self, query: str, model: str | None = None, timeout: float = 6.0) -> list[float] | None:
        key = f"{self._embed_model(model)}:{query.strip().lower()}"
        cached = self._embed_cache.get(key)
        if cached is not None:
            return cached
        if not self._tunnel.is_alive():
            return None
        try:
            vecs = await self.embed(query.strip(), model=model, keep_alive="1m", timeout=timeout)
            if not vecs:
                return None
            vec = vecs[0]
            if len(self._embed_cache) >= self._max_embed_cache:
                oldest = next(iter(self._embed_cache))
                self._embed_cache.pop(oldest, None)
            self._embed_cache[key] = vec
            return vec
        except Exception:
            return None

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
        fmt: str | None = None,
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
        if fmt:
            payload["format"] = fmt
        if options:
            payload["options"] = options
        if think is not None:
            payload["think"] = think
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await self._post(client, "/api/generate", payload)
            if resp.status_code == 400 and "think" in payload:
                payload.pop("think", None)
                resp = await self._post(client, "/api/generate", payload)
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
            resp = await self._post(client, "/api/chat", payload)
            if resp.status_code == 400 and "think" in payload:
                payload.pop("think", None)
                resp = await self._post(client, "/api/chat", payload)
            resp.raise_for_status()
            return resp.json()

    async def unload(self, model: str | None = None) -> dict[str, Any]:
        """Free a model we loaded. The server is shared, so one that others use too is left to lapse."""
        if not self._tunnel.is_alive():
            return {"unloaded": False, "reason": "tunnel not connected"}
        target = self._model(model)
        if target not in self._loaded_by_us:
            return {"unloaded": False, "model": target, "reason": "not loaded by this app"}
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                remaining = (await self._running(client)).get(target)
                lapses_at = self._loaded_by_us.pop(target)
                if remaining is None:
                    return {"unloaded": False, "model": target, "reason": "no longer loaded"}
                # A later request from someone else has extended the time it stays loaded.
                if remaining > lapses_at - time.monotonic() + 5:
                    return {"unloaded": False, "model": target, "reason": "in use by someone else"}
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
    def _clean_suggestion(text: Any) -> str:
        """Drop the quotes and list punctuation models leave around a suggestion (', toilet type')."""
        return str(text).strip(" \t\r\n\"',;:-")

    @staticmethod
    def _parse_suggestions(raw: str, prefix: str) -> list[str]:
        match = JSON_ARRAY_RE.search(raw)
        if match:
            try:
                parsed = json.loads(match.group(0))
                if isinstance(parsed, list):
                    cleaned = [OllamaClient._clean_suggestion(x) for x in parsed]
                    return [c for c in cleaned if c and c.lower() != prefix.strip().lower() and len(c) <= 80]
            except json.JSONDecodeError:
                pass
        lines: list[str] = []
        for line in raw.splitlines():
            s = OllamaClient._clean_suggestion(re.sub(r"^\s*[-*\d.)]+\s*", "", line))
            if s and len(s) <= 80 and s.lower() != prefix.strip().lower():
                lines.append(s)
        return lines

    @staticmethod
    def _split_answer_and_followups(
        raw: str,
        fallback_entities: list[dict[str, Any]] | None = None,
    ) -> tuple[str, list[str]]:
        text = (raw or "").strip()
        follow_ups: list[str] = []

        # Parse trailing FOLLOW_UPS: section if present
        marker = re.search(r"\n+\s*(?:\*\*)?FOLLOW[_\s-]*UPS(?:\*\*)?\s*:\s*\n?", text, flags=re.IGNORECASE)
        if marker:
            answer = text[: marker.start()].strip()
            tail = text[marker.end() :].strip()
            for line in tail.splitlines():
                cleaned = re.sub(r"^\s*(?:[-*•]+|\d+[.)]+)\s*", "", line).strip().strip('"').strip("'")
                if cleaned and len(cleaned) <= 100:
                    if not cleaned.endswith("?"):
                        cleaned += "?"
                    follow_ups.append(cleaned)
            follow_ups = follow_ups[:3]
        else:
            answer = text

        if not follow_ups and fallback_entities:
            top = fallback_entities[0]
            top_label = (top.get("label") or top.get("local_name") or "").strip()
            top_kind = (top.get("kind") or "Entity").strip()
            if top_label:
                if top_kind == "Dataset":
                    follow_ups = [
                        f"What dimensions are in {top_label}?",
                        f"Which properties describe {top_label}?",
                    ]
                elif top_kind == "Class":
                    follow_ups = [
                        f"What attributes define {top_label}?",
                        f"Which entities reference {top_label}?",
                    ]
                else:
                    follow_ups = [
                        f"What is {top_label} connected to?",
                        f"Which administrative units relate to {top_label}?",
                    ]

        return answer, follow_ups[:3]

    async def plan_analytics(
        self,
        questions: list[str],
        catalog: dict[str, Any],
        model: str | None = None,
    ) -> dict[str, Any]:
        """Translate the latest question into an analytics plan. The plan is untrusted input."""
        system = (
            "You turn questions about a statistical database into a JSON plan. You never answer the question.\n"
            "Reply with ONE JSON object in one of these forms:\n"
            '1. {"intent":"compute","dataset":"...","measure":"...","aggregate":"sum|avg|count",'
            '"group_by":["LEVEL"],"filters":[{"level":"LEVEL","values":["name"]}],"order":"desc|asc","limit":10}\n'
            '2. {"intent":"unsupported","reason":"rate|forecast|recommendation"}\n'
            '3. {"intent":"lookup"}\n\n'
            "Rules:\n"
            "- Use only datasets, measures and levels from the catalog. A dataset has only the levels in its own "
            "list; what each level means, and its possible values, is described once under levels. If the topic matches a dataset listed under "
            "datasets_without_records, still use form 1 with that dataset name.\n"
            "- aggregate is sum unless the question asks for an average per record or the number of records.\n"
            "- group_by has 0 to 2 levels. Leave it empty for a single total. To compare named places, filter to "
            "them and group by the same level.\n"
            "- A place's level: ADM1 division, ADM2 district, ADM3 upazila/thana, ADM4 union/ward, ADM5 "
            "mouza/mahalla. If a name is both a division and a district and the question doesn't say, use ADM2.\n"
            "- order is desc for most/highest, asc for least/lowest. limit is how many rows to show: 1-50, default "
            "10, and enough to show every group when the question asks for a full breakdown.\n"
            "- unsupported/rate: asks what percentage or rate of all households have something. Share of the "
            "recorded total is NOT a rate; use form 1.\n"
            "- unsupported/forecast: asks about the future. unsupported/recommendation: asks what someone should do.\n"
            "- lookup: anything else, such as definitions, what a dataset contains, or topics not in the catalog."
        )
        earlier = "\n".join(f"- {q}" for q in questions[:-1])
        prompt = (
            f"Catalog:\n{json.dumps(catalog, ensure_ascii=False)}\n\n"
            + (f"Earlier questions, for context only:\n{earlier}\n\n" if earlier else "")
            + f"Question: {questions[-1]}\n\nJSON plan:"
        )
        data = await self.generate(
            prompt=prompt,
            model=model,
            system=system,
            options={"num_predict": 300, "temperature": 0, "num_ctx": 8192},
            think=False,
            timeout=60.0,
            fmt="json",
        )
        plan = json.loads(data.get("response") or "")
        if not isinstance(plan, dict):
            raise ValueError("analytics plan is not a JSON object")
        return plan

    async def explain_analytics(
        self,
        question: str,
        result: dict[str, Any],
        model: str | None = None,
    ) -> str:
        """Two or three sentences of prose about figures that have already been computed."""
        facts = {k: v for k, v in result.items() if k not in ("rows", "dataset_iri")}
        facts["rows"] = [{k: v for k, v in r.items() if k != "iris"} for r in result["rows"]]
        system = (
            "You explain a computed table to a non-technical reader in 2-3 plain sentences, in the language of the "
            "question. Lead with the direct answer. Copy numbers exactly as given, in full; never round, convert, "
            "add, subtract or estimate. Use nothing beyond the data: no causes, predictions or advice. "
            "If the notes say the figures are counts and not a rate, don't describe them as access, coverage or "
            "a rate. Don't list the rows; the table is shown separately."
        )
        data = await self.generate(
            prompt=f"Question: {question}\n\nComputed data:\n{json.dumps(facts, ensure_ascii=False)}\n\nExplanation:",
            model=model,
            system=system,
            options={"num_predict": 220, "temperature": 0.1, "num_ctx": 8192},
            think=False,
            timeout=60.0,
        )
        return (data.get("response") or "").strip()

    async def generate_overview(
        self,
        query: str,
        kg_results: list[dict[str, Any]],
        model: str | None = None,
    ) -> dict[str, Any]:
        kg_lines = []
        citations: list[dict[str, str]] = []
        for item in kg_results[:10]:
            iri = item.get("iri", "")
            label = item.get("label", item.get("local_name", ""))
            kind = item.get("kind", "Entity")
            src = item.get("source_file", "")
            kg_label = item.get("kg_label", "")
            snippets = "; ".join(item.get("snippets", [])[:4])
            linked = item.get("linked_kgs") or []
            cross_str = ""
            if linked:
                cross_str = " | cross_kg: " + ", ".join(
                    f"{lk.get('target_label', '')} ({lk.get('target_kg_label', '')}, {lk.get('relation', '')})"
                    for lk in linked[:2]
                )
            kg_tag = f" [kg={kg_label}]" if kg_label else ""
            kg_lines.append(
                f"- [{label}] ({kind}){kg_tag} IRI={iri} file={src}"
                + (f" | {snippets}" if snippets else "")
                + cross_str
            )
            citations.append({"label": label, "iri": iri, "kind": kind})

        system = (
            "You are BDAI Search's grounded research assistant for the federated BIKE-CSECU Knowledge Graph "
            "(Bangladesh socioeconomic datasets and dimension RDF/QB4OLAP KGs). "
            "Write a crisp, factual 3-5 sentence overview directly answering the user's query using "
            "ONLY the provided BIKE-CSECU Knowledge Graph context. When results span multiple KG partitions "
            "or include `cross_kg` links, explicitly synthesize how those datasets and dimensions connect. "
            "Reference matched entity names plainly and never invent statistics, external facts, or IRIs not in the context.\n\n"
            "After a blank line, append EXACTLY:\n"
            "FOLLOW_UPS:\n"
            "- <short question 1>\n"
            "- <short question 2>\n"
            "- <short question 3>\n"
            "Each follow-up must be 4-10 words, end with '?', and be answerable from the graph context."
        )
        prompt = (
            f"Query: {query}\n\n"
            f"BIKE-CSECU KG Matches:\n{chr(10).join(kg_lines) if kg_lines else '(none)'}\n\n"
            "Provide the concise overview followed by FOLLOW_UPS:"
        )

        target_model = self._model(model)
        data = await self.generate(
            prompt=prompt,
            model=target_model,
            system=system,
            options={"num_predict": 320, "temperature": 0.2},
            think=False,
            timeout=90.0,
        )
        answer, follow_ups = self._split_answer_and_followups(data.get("response") or "", kg_results)
        return {
            "query": query,
            "model": target_model,
            "text": answer,
            "citations": citations,
            "follow_ups": follow_ups,
            "total_duration_ms": round(data.get("total_duration", 0) / 1_000_000, 1) if data.get("total_duration") else None,
        }

    async def generate_followup(
        self,
        messages: list[dict[str, str]],
        kg_results: list[dict[str, Any]],
        entity_context: dict[str, Any] | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        kg_lines = []
        citations: list[dict[str, str]] = []
        seen_iris: set[str] = set()

        if entity_context:
            e_iri = entity_context.get("iri", "")
            e_label = entity_context.get("label", entity_context.get("local_name", ""))
            e_kind = entity_context.get("kind", "Entity")
            e_kg_label = entity_context.get("kg_label", "")
            if e_iri:
                citations.append({"label": e_label, "iri": e_iri, "kind": e_kind})
                seen_iris.add(e_iri)
            out_lines = [
                f"  - {t['predicate_label']}: {t['object_label']}"
                for t in entity_context.get("outgoing", [])[:25]
            ]
            in_lines = [
                f"  - <- {t['predicate_label']} from {t['subject_label']}"
                for t in entity_context.get("incoming", [])[:15]
            ]
            xkg_lines = [
                f"  - [{lk.get('relation', 'relatedMatch')}] {lk.get('target_label', '')} "
                f"({lk.get('target_kg_label', '')}, score={lk.get('score', 0)}, via {lk.get('method', '')})"
                for lk in (entity_context.get("cross_kg_links") or [])[:8]
            ]
            kg_tag = f" [kg={e_kg_label}]" if e_kg_label else ""
            kg_lines.append(
                f"Focused Entity: [{e_label}] ({e_kind}){kg_tag} IRI={e_iri}\n"
                + ("\n".join(out_lines) + "\n" if out_lines else "")
                + ("\n".join(in_lines) + "\n" if in_lines else "")
                + ("Cross-KG Aligned Entities:\n" + "\n".join(xkg_lines) if xkg_lines else "")
            )

        for item in kg_results[:10]:
            iri = item.get("iri", "")
            if not iri or iri in seen_iris:
                continue
            seen_iris.add(iri)
            label = item.get("label", item.get("local_name", ""))
            kind = item.get("kind", "Entity")
            src = item.get("source_file", "")
            kg_label = item.get("kg_label", "")
            snippets = "; ".join(item.get("snippets", [])[:4])
            linked = item.get("linked_kgs") or []
            cross_str = ""
            if linked:
                cross_str = " | cross_kg: " + ", ".join(
                    f"{lk.get('target_label', '')} ({lk.get('target_kg_label', '')}, {lk.get('relation', '')})"
                    for lk in linked[:2]
                )
            kg_tag = f" [kg={kg_label}]" if kg_label else ""
            kg_lines.append(
                f"- [{label}] ({kind}){kg_tag} IRI={iri} file={src}"
                + (f" | {snippets}" if snippets else "")
                + cross_str
            )
            citations.append({"label": label, "iri": iri, "kind": kind})

        system = (
            "You are BDAI Search AI Mode, a concise multi-turn research assistant grounded strictly "
            "in the federated BIKE-CSECU Bangladesh Knowledge Graph (RDF/QB4OLAP datasets, dimensions, classes, "
            "properties, and administrative units linked across KG partitions). Answer clearly in short paragraphs "
            "or clean bullets using ONLY the provided context, synthesizing cross-KG links when present. "
            "Never invent numbers, external facts, or IRIs.\n\n"
            "After a blank line, append EXACTLY:\n"
            "FOLLOW_UPS:\n"
            "- <short follow-up question 1>\n"
            "- <short follow-up question 2>\n"
            "- <short follow-up question 3>\n"
            "Each follow-up must be 4-10 words and end with '?'."
        )

        context_block = f"Retrieved BIKE-CSECU KG Context:\n{chr(10).join(kg_lines) if kg_lines else '(none)'}"
        chat_messages: list[dict[str, str]] = [
            {"role": "system", "content": f"{system}\n\n{context_block}"}
        ]
        for msg in messages[-10:]:
            role = msg.get("role", "user")
            content = (msg.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                chat_messages.append({"role": role, "content": content})

        target_model = self._model(model)
        data = await self.chat(
            messages=chat_messages,
            model=target_model,
            options={"num_predict": 1200, "temperature": 0.25, "num_ctx": 8192},
            think=False,
            timeout=90.0,
        )
        raw = (data.get("message", {}).get("content") or "").strip()
        answer, follow_ups = self._split_answer_and_followups(raw, kg_results)
        return {
            "model": target_model,
            "answer": answer,
            "citations": citations[:8],
            "follow_ups": follow_ups,
            "total_duration_ms": round(data.get("total_duration", 0) / 1_000_000, 1) if data.get("total_duration") else None,
        }
