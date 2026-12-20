"""FastAPI entry point for Entity-Torch."""

from __future__ import annotations

import asyncio
import urllib.parse
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import settings
from app.kg_store import KGStore
from app.ollama_client import OllamaClient
from app.tunnel import SSHOllamaTunnel
from app.wikidata import USER_AGENT as WIKIDATA_USER_AGENT, WikidataClient

tunnel = SSHOllamaTunnel(settings)
ollama = OllamaClient(settings, tunnel)
kg_store = KGStore(settings.db_path)
wikidata = WikidataClient()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Start SSH tunnel to remote Ollama in a worker thread so startup never blocks
    await asyncio.to_thread(tunnel.start)
    try:
        yield
    finally:
        # SERVER.md compliance: unload default model (keep_alive: 0) and close SSH tunnel cleanly
        try:
            await ollama.unload(settings.ollama_model)
        except Exception:
            pass
        await asyncio.to_thread(tunnel.stop)


app = FastAPI(
    title="Entity-Torch API",
    description="Semantic Knowledge Graph search engine for BIKE-CSECU /knowledgegraph/ with Wikidata enrichment and SSH-tunneled Ollama AI.",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class OverviewRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500)
    model: str | None = None


class GenerateRequest(BaseModel):
    prompt: str = Field(..., min_length=1)
    model: str | None = None
    system: str | None = None
    options: dict[str, Any] | None = None
    keep_alive: str | int | None = None
    think: bool | None = None


class ChatRequest(BaseModel):
    messages: list[dict[str, str]]
    model: str | None = None
    options: dict[str, Any] | None = None
    keep_alive: str | int | None = None
    think: bool | None = None


class UnloadRequest(BaseModel):
    model: str | None = None


@app.get("/api/stats")
async def api_stats() -> dict[str, Any]:
    return {
        "kg": kg_store.get_stats(),
        "ollama": {
            "connected": tunnel.is_alive(),
            "default_model": settings.ollama_model,
            "local_port": settings.local_ollama_port,
        },
    }


@app.get("/api/search")
async def api_search(
    q: str = Query(..., min_length=1),
    kind: str | None = Query(None),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    kg_task = asyncio.to_thread(kg_store.search, q, kind, limit, offset)
    wd_task = wikidata.search_entities(q, limit=6)
    kg_res, wd_res = await asyncio.gather(kg_task, wd_task)
    return {
        **kg_res,
        "wikidata": wd_res,
    }


@app.get("/api/suggest")
async def api_suggest(
    q: str = Query(..., min_length=1),
    ai: bool = Query(True),
    model: str | None = Query(None),
    limit: int = Query(7, ge=1, le=15),
) -> dict[str, Any]:
    entities = await asyncio.to_thread(kg_store.suggest, q, limit)
    ai_suggestions: list[str] = []
    if ai and len(q.strip()) >= 2 and not q.strip().startswith("http"):
        ai_suggestions = await ollama.complete_query(q, entities, model=model)
    return {
        "query": q,
        "entities": entities,
        "ai_suggestions": ai_suggestions,
        "model": model or settings.ollama_model,
    }


@app.get("/api/entity")
async def api_entity(
    iri: str = Query(..., min_length=1),
    limit_triples: int = Query(100, ge=10, le=300),
) -> dict[str, Any]:
    entity = await asyncio.to_thread(kg_store.get_entity, iri, limit_triples)
    if not entity:
        raise HTTPException(status_code=404, detail=f"Entity not found: {iri}")

    wd_summary: dict[str, Any] | None = None
    label = entity.get("label", "").strip()
    if label and not label.replace("_", "").isdigit() and len(label) <= 80:
        wd_hits = await wikidata.search_entities(label, limit=1)
        if wd_hits:
            wd_summary = await wikidata.get_entity_summary(wd_hits[0]["id"])

    return {
        **entity,
        "wikidata": wd_summary,
    }


@app.get("/api/triples")
async def api_triples(
    q: str = Query(..., min_length=1),
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    rows = await asyncio.to_thread(kg_store.search_triples, q, limit)
    return {"query": q, "total": len(rows), "triples": rows}


@app.get("/api/wikidata")
async def api_wikidata(
    q: str = Query(..., min_length=1),
    limit: int = Query(8, ge=1, le=20),
) -> dict[str, Any]:
    results = await wikidata.search_entities(q, limit=limit)
    return {"query": q, "results": results}


@app.get("/api/wikidata/thumb")
async def api_wikidata_thumb(file: str = Query(..., min_length=1, max_length=200)):
    clean = file.strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean:
        raise HTTPException(status_code=400, detail="Invalid Wikimedia filename")
    url = f"https://commons.wikimedia.org/wiki/Special:FilePath/{urllib.parse.quote(clean)}?width=320"
    try:
        async with httpx.AsyncClient(
            timeout=10.0,
            follow_redirects=True,
            headers={"User-Agent": WIKIDATA_USER_AGENT},
        ) as client:
            resp = await client.get(url)
            ctype = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
            if resp.status_code != 200 or not ctype.startswith("image/"):
                raise HTTPException(status_code=404, detail="Thumbnail unavailable")
            return Response(
                content=resp.content,
                media_type=ctype,
                headers={"Cache-Control": "public, max-age=86400"},
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"Thumbnail fetch failed: {exc}") from exc


@app.post("/api/ai/overview")
async def api_ai_overview(body: OverviewRequest) -> dict[str, Any]:
    kg_res, wd_res = await asyncio.gather(
        asyncio.to_thread(kg_store.search, body.query, None, 8, 0),
        wikidata.search_entities(body.query, limit=4),
    )
    try:
        return await ollama.generate_overview(
            query=body.query,
            kg_results=kg_res.get("results", []),
            wikidata_results=wd_res,
            model=body.model,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Ollama overview failed: {exc}") from exc


# --- Exposed SSH-Tunneled Ollama Gateway API ---


@app.get("/api/ollama/health")
async def api_ollama_health() -> dict[str, Any]:
    if not tunnel.is_alive():
        await asyncio.to_thread(tunnel.ensure_connected)
    return await ollama.health()


@app.get("/api/ollama/models")
async def api_ollama_models() -> dict[str, Any]:
    try:
        models = await ollama.list_models()
        return {"default_model": settings.ollama_model, "models": models}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Failed to list Ollama models: {exc}") from exc


@app.post("/api/ollama/generate")
async def api_ollama_generate(body: GenerateRequest) -> dict[str, Any]:
    try:
        return await ollama.generate(
            prompt=body.prompt,
            model=body.model,
            system=body.system,
            options=body.options,
            keep_alive=body.keep_alive,
            think=body.think,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Ollama generate failed: {exc}") from exc


@app.post("/api/ollama/chat")
async def api_ollama_chat(body: ChatRequest) -> dict[str, Any]:
    try:
        return await ollama.chat(
            messages=body.messages,
            model=body.model,
            options=body.options,
            keep_alive=body.keep_alive,
            think=body.think,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Ollama chat failed: {exc}") from exc


@app.post("/api/ollama/unload")
async def api_ollama_unload(body: UnloadRequest | None = None) -> dict[str, Any]:
    return await ollama.unload(body.model if body else None)


# --- Built React Frontend Serving ---

dist_dir = settings.frontend_dist_dir
if (dist_dir / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(dist_dir / "assets")), name="assets")


@app.get("/{full_path:path}")
async def serve_spa(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API route not found")
    index_file = dist_dir / "index.html"
    if not index_file.exists():
        return {"message": "Entity-Torch API is running. Build frontend with `cd frontend && npm run build`."}
    candidate = (dist_dir / full_path).resolve()
    if full_path and candidate.is_file() and str(candidate).startswith(str(dist_dir.resolve())):
        return FileResponse(str(candidate))
    return FileResponse(str(index_file))
