"""FastAPI entry point for BDAI Search."""

from __future__ import annotations

import asyncio
import logging
import threading
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from app import analytics
from app.analytics import AnalyticsEngine, AnalyticsError, AnalyticsPlan
from app.config import settings
from app.kg_admin import KGAdmin
from app.kg_admin_api import build_router as build_kg_admin_router
from app.kg_store import KGStore
from app.ollama_client import OllamaClient
from app.tunnel import SSHOllamaTunnel

log = logging.getLogger(__name__)

tunnel = SSHOllamaTunnel(settings)
ollama = OllamaClient(settings, tunnel)
kg_store = KGStore(settings.db_path, settings.embeddings_path, settings.observations_path)
analytics_engine = AnalyticsEngine(settings.db_path, settings.observations_path)
kg_admin = KGAdmin(
    db_path=settings.db_path,
    admin_db_path=settings.kg_admin_db_path,
    embeddings_path=settings.embeddings_path,
    embed_model=settings.ollama_embed_model,
    on_embeddings_changed=kg_store.reload_embeddings,
)


def _warm_analytics() -> None:
    try:
        analytics_engine.ensure_loaded()
    except Exception as exc:
        log.warning("Analytics preload failed: %s", exc)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Start SSH tunnel to remote Ollama in a worker thread so startup never blocks
    await asyncio.to_thread(tunnel.start)
    # Reading the observations takes a few seconds (longer on a cold disk), so do it before the first question
    threading.Thread(target=_warm_analytics, name="analytics-preload", daemon=True).start()
    try:
        yield
    finally:
        # SERVER.md compliance: unload models we may have used (keep_alive: 0) and close SSH tunnel cleanly
        for m in {settings.ollama_model, settings.ollama_embed_model}:
            try:
                await ollama.unload(m)
            except Exception:
                pass
        await asyncio.to_thread(tunnel.stop)


app = FastAPI(
    title="BDAI Search API",
    description="Semantic Knowledge Graph search engine for BIKE-CSECU /knowledgegraph/ with SSH-tunneled Ollama AI.",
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


class FollowUpMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=4000)


class FollowUpRequest(BaseModel):
    messages: list[FollowUpMessage] = Field(..., min_length=1, max_length=24)
    model: str | None = None
    entity_iri: str | None = None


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


class EmbedRequest(BaseModel):
    input: str | list[str]
    model: str | None = None
    keep_alive: str | int | None = None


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
    kg: str | None = Query(None),
    federated: bool = Query(True),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    q_trim = q.strip()
    q_emb: list[float] | None = None
    if q_trim and q_trim != "*" and "://" not in q_trim:
        q_emb = await ollama.embed_query(q_trim)
    return await asyncio.to_thread(kg_store.search, q, kind, limit, offset, q_emb, kg, federated)


@app.get("/api/kgs")
async def api_kgs() -> dict[str, Any]:
    return await asyncio.to_thread(kg_store.list_kgs)


@app.get("/api/links")
async def api_links(
    iri: str = Query(..., min_length=1),
    limit: int = Query(16, ge=1, le=50),
) -> dict[str, Any]:
    links = await asyncio.to_thread(kg_store.get_cross_kg_links, iri, limit)
    return {"iri": iri, "links": links}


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
    limit_triples: int = Query(150, ge=10, le=500),
) -> dict[str, Any]:
    entity = await asyncio.to_thread(kg_store.get_entity, iri, limit_triples)
    if not entity:
        raise HTTPException(status_code=404, detail=f"Entity not found: {iri}")
    return entity


@app.get("/api/entity/figures")
async def api_entity_figures(iri: str = Query(..., min_length=1)) -> dict[str, Any]:
    """Totals for an area or category from every dataset; empty for anything else."""
    try:
        figures = await asyncio.to_thread(analytics_engine.figures, iri.strip())
    except AnalyticsError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"iri": iri.strip(), "figures": figures}


@app.get("/api/triples")
async def api_triples(
    q: str = Query(..., min_length=1),
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    rows = await asyncio.to_thread(kg_store.search_triples, q, limit)
    return {"query": q, "total": len(rows), "triples": rows}


# --- Analytics: computed answers over qb:Observation records ---


@app.get("/api/analytics/catalog")
async def api_analytics_catalog() -> dict[str, Any]:
    try:
        return await asyncio.to_thread(analytics_engine.catalog)
    except AnalyticsError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/analytics/query")
async def api_analytics_query(plan: AnalyticsPlan) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(analytics_engine.run, plan)
    except AnalyticsError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


async def _analytics_answer(questions: list[str], model: str | None) -> dict[str, Any] | None:
    """Answer the last question by calculation, or return None to use the search-grounded answer."""
    question = questions[-1]
    # An earlier analytical question makes a short follow-up ("and in Khulna?") analytical too.
    if not any(analytics.looks_analytical(q) for q in questions[-2:]):
        return None
    try:
        catalog = await asyncio.to_thread(analytics_engine.catalog)
        if not catalog["datasets"]:
            return None
        raw = await ollama.plan_analytics(questions[-4:], analytics.compact_catalog(catalog), model=model)
        intent = raw.get("intent")
        if intent == "unsupported" and raw.get("reason") in analytics.UNSUPPORTED:
            return {"text": analytics.UNSUPPORTED[raw["reason"]], "result": None, "citations": [], "follow_ups": []}
        if intent != "compute":
            return None
        plan = AnalyticsPlan.model_validate({k: v for k, v in raw.items() if v is not None})
    except (ValidationError, ValueError) as exc:
        log.info("No usable analytics plan: %s", exc)
        return None
    except Exception as exc:
        log.warning("Analytics planning failed: %s", exc)
        return None

    try:
        result = await asyncio.to_thread(analytics_engine.run, plan)
    except AnalyticsError as exc:
        return {"text": str(exc), "result": None, "citations": [], "follow_ups": []}

    explanation: str | None = None
    try:
        explanation = await ollama.explain_analytics(question, result, model=model)
        if not analytics.numbers_are_grounded(explanation, result, question):
            log.info("Discarded an explanation containing figures that were not computed")
            explanation = None
    except Exception as exc:
        log.warning("Analytics explanation failed: %s", exc)

    citations = [{"label": result["dataset"], "iri": result["dataset_iri"], "kind": "Dataset"}]
    for row in result["rows"][:7]:
        # The most specific unit in the row; with two groupings that is the second one.
        if row["iris"]:
            citations.append(
                {"label": list(row["group"].values())[-1], "iri": row["iris"][-1], "kind": "LevelMember"}
            )
    unique = list({c["iri"]: c for c in citations}.values())
    return {
        "text": analytics.render(result, explanation),
        "result": result,
        "citations": unique,
        "follow_ups": analytics.follow_ups(result, catalog),
    }


@app.post("/api/ai/overview")
async def api_ai_overview(body: OverviewRequest) -> dict[str, Any]:
    q_trim = body.query.strip()
    computed = await _analytics_answer([q_trim], body.model) if q_trim else None
    if computed:
        return {
            "query": body.query,
            "model": body.model or settings.ollama_model,
            "text": computed["text"],
            "citations": computed["citations"],
            "follow_ups": computed["follow_ups"],
            "total_duration_ms": None,
            "analytics": computed["result"],
        }
    q_emb = await ollama.embed_query(q_trim) if (q_trim and q_trim != "*" and "://" not in q_trim) else None
    kg_res = await asyncio.to_thread(kg_store.search, body.query, None, 10, 0, q_emb, None, True)
    try:
        return await ollama.generate_overview(
            query=body.query,
            kg_results=kg_res.get("results", []),
            model=body.model,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Ollama overview failed: {exc}") from exc


@app.post("/api/ai/followup")
async def api_ai_followup(body: FollowUpRequest) -> dict[str, Any]:
    # Retrieve grounded KG context for the latest user question
    latest_user = next(
        (m.content.strip() for m in reversed(body.messages) if m.role == "user" and m.content.strip()),
        "",
    )
    if not latest_user:
        raise HTTPException(status_code=422, detail="At least one user message is required")

    # A question about a focused entity needs that entity's facts, so it keeps the search-grounded path.
    if not body.entity_iri:
        asked = [m.content.strip() for m in body.messages if m.role == "user" and m.content.strip()]
        computed = await _analytics_answer(asked, body.model)
        if computed:
            return {
                "model": body.model or settings.ollama_model,
                "answer": computed["text"],
                "citations": computed["citations"],
                "follow_ups": computed["follow_ups"],
                "total_duration_ms": None,
                "analytics": computed["result"],
            }

    q_emb = (
        await ollama.embed_query(latest_user)
        if (latest_user != "*" and "://" not in latest_user)
        else None
    )
    kg_task = asyncio.to_thread(kg_store.search, latest_user, None, 10, 0, q_emb, None, True)
    ent_task = (
        asyncio.to_thread(kg_store.get_entity, body.entity_iri, 80)
        if body.entity_iri
        else None
    )
    if ent_task is not None:
        kg_res, entity_ctx = await asyncio.gather(kg_task, ent_task)
    else:
        kg_res = await kg_task
        entity_ctx = None

    try:
        return await ollama.generate_followup(
            messages=[m.model_dump() for m in body.messages],
            kg_results=kg_res.get("results", []),
            entity_context=entity_ctx,
            model=body.model,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Ollama follow-up failed: {exc}") from exc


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


@app.post("/api/ollama/embed")
async def api_ollama_embed(body: EmbedRequest) -> dict[str, Any]:
    try:
        embeddings = await ollama.embed(
            texts=body.input,
            model=body.model,
            keep_alive=body.keep_alive,
        )
        return {
            "model": body.model or settings.ollama_embed_model,
            "embeddings": embeddings,
        }
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Ollama embed failed: {exc}") from exc


# --- KG management section (/api/kg-admin, token-protected) ---


async def _embed_documents(texts: list[str]) -> list[list[float]]:
    return await ollama.embed(texts, keep_alive="2m", timeout=180.0)


app.include_router(build_kg_admin_router(kg_admin, settings.kg_admin_token, _embed_documents))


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
        return {"message": "BDAI Search API is running. Build frontend with `cd frontend && npm run build`."}
    candidate = (dist_dir / full_path).resolve()
    if full_path and candidate.is_file() and str(candidate).startswith(str(dist_dir.resolve())):
        return FileResponse(str(candidate))
    return FileResponse(str(index_file))
