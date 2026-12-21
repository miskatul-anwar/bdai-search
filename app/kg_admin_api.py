"""`/api/kg-admin` — the KG management section of the backend.

Every route needs the admin token (`KG_ADMIN_TOKEN`), sent as `Authorization: Bearer <token>`
or `X-KG-Admin-Token: <token>`. With no token configured the whole section answers 503.
"""

from __future__ import annotations

import asyncio
import hmac
from typing import Any, Awaitable, Callable, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from app.kg_admin import MODES, KGAdmin, KGAdminError, KGConflictError, ParsedInput, parse_input

MAX_CONTENT_CHARS = 30_000_000
Mode = Literal["merge", "patch", "replace", "sync", "delete"]


class KGInput(BaseModel):
    content: str = Field(..., min_length=1, max_length=MAX_CONTENT_CHARS, description="Turtle, N-Triples, JSON-LD, RDF/XML, N-Quads, TriG or simple JSON.")
    format: str | None = Field(None, description="turtle | nt | nquads | trig | json-ld | xml | n3 | json (simple). Detected when omitted.")
    filename: str | None = Field(None, max_length=255, description="Used only to detect the format from its extension.")
    rebase: bool = Field(True, description="Rewrite https://bike-csecu.com/knowledgegraph/ IRIs to the public BDAI base.")


class EmbedOptions(BaseModel):
    embed: bool = Field(True, description="Embed changed entities and update the vector index.")
    link: bool = Field(True, description="Link changed entities to their nearest neighbours in other KGs.")
    wait_for_embedding: bool = Field(False, description="Wait for embedding to finish instead of running it as a job.")
    link_top_k: int = Field(5, ge=1, le=50)
    link_min_cosine: float = Field(0.6, ge=0.0, le=1.0)


class ChangeMeta(BaseModel):
    source: str = Field("", max_length=120, description="Short name for where the data came from; becomes admin/<source>.")
    author: str = Field("", max_length=120)
    message: str = Field("", max_length=2000)


class DiffRequest(KGInput):
    mode: Mode = "merge"
    source_file: str | None = Field(
        None, max_length=255, description="Mode 'sync' only: the file whose contribution the input replaces, e.g. dimensions/geography/tbox.ttl."
    )


class ApplyRequest(DiffRequest, EmbedOptions, ChangeMeta):
    dry_run: bool = False


class EntityUpsertRequest(EmbedOptions, ChangeMeta):
    entity: dict[str, Any] = Field(..., description="Simple-JSON entity: {iri, label?, type?, properties?}.")
    prefixes: dict[str, str] | None = None
    mode: Mode = "patch"
    dry_run: bool = False


class CompareSide(BaseModel):
    content: str = Field(..., min_length=1, max_length=MAX_CONTENT_CHARS)
    format: str | None = None
    filename: str | None = None


class CompareRequest(BaseModel):
    old: CompareSide
    new: CompareSide
    rebase: bool = True


class RevertRequest(EmbedOptions):
    force: bool = False
    author: str = Field("", max_length=120)
    message: str = Field("", max_length=2000)


class ReplayRequest(EmbedOptions):
    since: str | None = Field(None, description="Only replay changesets created after this ISO timestamp.")


class EmbedRequest(BaseModel):
    iris: list[str] | None = Field(None, max_length=5000)
    missing: bool = Field(False, description="Embed entities that have no vector yet (admin-added first).")
    limit: int = Field(500, ge=1, le=5000)
    link: bool = True
    wait: bool = False
    link_top_k: int = Field(5, ge=1, le=50)
    link_min_cosine: float = Field(0.6, ge=0.0, le=1.0)


class RelinkRequest(BaseModel):
    max_per_entity: int = Field(12, ge=1, le=50)
    max_per_target_kg: int = Field(5, ge=1, le=20)


def build_router(
    admin: KGAdmin,
    admin_token: str,
    embed_fn: Callable[[list[str]], Awaitable[list[list[float]]]],
) -> APIRouter:
    background: set[asyncio.Task] = set()

    def require_admin(
        authorization: str | None = Header(None),
        x_kg_admin_token: str | None = Header(None),
    ) -> None:
        if not admin_token:
            raise HTTPException(status_code=503, detail="KG admin is disabled: set KG_ADMIN_TOKEN in .env.")
        supplied = x_kg_admin_token or ""
        if not supplied and authorization and authorization.lower().startswith("bearer "):
            supplied = authorization[7:].strip()
        if not supplied or not hmac.compare_digest(supplied.encode(), admin_token.encode()):
            raise HTTPException(status_code=401, detail="Missing or invalid KG admin token.")

    router = APIRouter(prefix="/api/kg-admin", tags=["kg-admin"], dependencies=[Depends(require_admin)])

    async def run(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        try:
            return await asyncio.to_thread(fn, *args, **kwargs)
        except KGConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except KGAdminError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"Not found: {exc.args[0] if exc.args else ''}") from exc

    async def parse(body: KGInput | CompareSide, rebase: bool | None = None) -> ParsedInput:
        return await run(
            parse_input,
            body.content,
            body.format,
            body.filename,
            body.rebase if rebase is None else rebase,
        )

    async def schedule_embedding(
        iris: list[str],
        deleted: list[str],
        opts: EmbedOptions | EmbedRequest,
        wait: bool,
    ) -> dict[str, Any] | None:
        if not iris and not deleted:
            return None
        top_k = opts.link_top_k
        min_cos = opts.link_min_cosine
        job = admin.new_job("embed", {"entities": len(iris), "deleted": len(deleted)})

        async def work() -> None:
            try:
                res = await admin.embed_and_link(
                    iris, embed_fn, deleted=deleted, link=opts.link, top_k=top_k, min_cosine=min_cos
                )
                admin.finish_job(job, result=res)
            except Exception as exc:  # tunnel down, model mismatch, ... — the KG change itself stands
                admin.finish_job(job, error=f"{type(exc).__name__}: {exc}")

        if wait:
            await work()
        else:
            task = asyncio.create_task(work())
            background.add(task)
            task.add_done_callback(background.discard)
        return job

    async def after_change(result: dict[str, Any], opts: EmbedOptions) -> dict[str, Any]:
        if result.get("applied") and opts.embed:
            cs = result["changeset"]
            deleted = cs["entities_deleted"]
            alive = [i for i in cs["entities_touched"] if i not in set(deleted)]
            result["embedding_job"] = await schedule_embedding(alive, deleted, opts, opts.wait_for_embedding)
        return result

    # ------------------------------------------------------------------ overview

    @router.get("/status")
    async def status() -> dict[str, Any]:
        return await run(admin.status)

    # ------------------------------------------------------------------ input checks

    @router.post("/validate")
    async def validate(body: KGInput) -> dict[str, Any]:
        """Parse the input and report problems without touching the KG."""
        parsed = await parse(body)
        return await run(admin.validate, parsed)

    @router.post("/diff")
    async def diff(body: DiffRequest) -> dict[str, Any]:
        """What applying the input with `mode` would change, entity by entity."""
        parsed = await parse(body)
        return await run(admin.diff, parsed, body.mode, body.source_file)

    @router.post("/compare")
    async def compare(body: CompareRequest) -> dict[str, Any]:
        """Diff two KG documents against each other (e.g. two versions of a Turtle file)."""
        old = await parse(body.old, body.rebase)
        new = await parse(body.new, body.rebase)
        return admin.compare(old, new)

    # ------------------------------------------------------------------ writes

    @router.post("/apply")
    async def apply(body: ApplyRequest) -> dict[str, Any]:
        """Ingest KG input: merge it into the existing web, patch or replace entries, or delete triples."""
        parsed = await parse(body)
        if body.dry_run:
            validation = await run(admin.validate, parsed)
            return {"applied": False, "dry_run": True, "validation": validation, "diff": await run(admin.diff, parsed, body.mode, body.source_file)}
        result = await run(
            admin.apply, parsed, body.mode, body.source, body.author, body.message, body.source_file
        )
        return await after_change(result, body)

    @router.post("/entity")
    async def upsert_entity(body: EntityUpsertRequest) -> dict[str, Any]:
        """Create or update one entry from a simple JSON form (default mode: patch)."""
        import json

        doc: dict[str, Any] = {"entities": [body.entity]}
        if body.prefixes:
            doc["prefixes"] = body.prefixes
        parsed = await run(parse_input, json.dumps(doc), "simple", None, True)
        if body.dry_run:
            return {"applied": False, "dry_run": True, "diff": await run(admin.diff, parsed, body.mode)}
        result = await run(
            admin.apply, parsed, body.mode, body.source or "entity-form", body.author, body.message
        )
        return await after_change(result, body)

    @router.get("/entity")
    async def get_entity(iri: str = Query(..., min_length=1), limit: int = Query(1000, ge=1, le=10000)) -> dict[str, Any]:
        """Raw triples, incoming-link count and change history of one entry."""
        ent = await run(admin.get_entity_raw, iri, limit)
        if ent is None:
            raise HTTPException(status_code=404, detail=f"Entity not found: {iri}")
        return ent

    @router.get("/entity/export", response_class=PlainTextResponse)
    async def export_entity(
        iri: str = Query(..., min_length=1),
        format: str = Query("turtle"),
    ) -> PlainTextResponse:
        """One entry serialized as Turtle (or nt / json-ld / xml / n3), ready to edit and re-apply."""
        text = await run(admin.export_entity, iri, format)
        media = {"json-ld": "application/ld+json", "jsonld": "application/ld+json", "xml": "application/rdf+xml"}
        return PlainTextResponse(text, media_type=media.get(format.lower(), "text/turtle"))

    @router.delete("/entity")
    async def delete_entity(
        iri: str = Query(..., min_length=1),
        cascade: bool = Query(False, description="Also remove triples in other entities that point at this one."),
        author: str = Query("", max_length=120),
        message: str = Query("", max_length=2000),
        embed: bool = Query(True, description="Drop its vector and its cross-KG links."),
    ) -> dict[str, Any]:
        result = await run(admin.delete_entity, iri, cascade, author, message)
        return await after_change(result, EmbedOptions(embed=embed, wait_for_embedding=True))

    # ------------------------------------------------------------------ history

    @router.get("/changesets")
    async def list_changesets(
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
        subject: str | None = Query(None, description="Only changesets that touched this entity."),
    ) -> dict[str, Any]:
        return await run(admin.list_changesets, limit, offset, subject)

    @router.get("/changesets/{cs_id}")
    async def get_changeset(cs_id: str, limit_ops: int = Query(2000, ge=0, le=100_000)) -> dict[str, Any]:
        cs = await run(admin.get_changeset, cs_id, limit_ops)
        if cs is None:
            raise HTTPException(status_code=404, detail=f"Changeset not found: {cs_id}")
        return cs

    @router.post("/changesets/{cs_id}/revert")
    async def revert_changeset(cs_id: str, body: RevertRequest | None = None) -> dict[str, Any]:
        body = body or RevertRequest()
        result = await run(admin.revert, cs_id, body.force, body.author, body.message)
        return await after_change(result, body)

    @router.post("/changesets/replay")
    async def replay_changesets(body: ReplayRequest | None = None) -> dict[str, Any]:
        """Re-apply the logged changesets after a full re-index (scripts/index_kg.py) wiped them."""
        body = body or ReplayRequest()
        result = await run(admin.replay_changesets, body.since)
        if body.embed and result["entities_touched"]:
            result["embedding_job"] = await schedule_embedding(
                result["entities_touched"], [], body, body.wait_for_embedding
            )
        return result

    # ------------------------------------------------------------------ vectors + web

    @router.post("/embed")
    async def embed(body: EmbedRequest) -> dict[str, Any]:
        """(Re-)embed given entities, or the ones still missing a vector, and link them into the web."""
        iris = list(dict.fromkeys(body.iris or []))
        if body.missing:
            iris += [i for i in await run(admin.missing_embeddings, body.limit) if i not in set(iris)]
        iris = iris[: body.limit]
        if not iris:
            return {"embedding_job": None, "message": "Nothing to embed."}
        return {"entities": len(iris), "embedding_job": await schedule_embedding(iris, [], body, body.wait)}

    @router.post("/relink")
    async def relink(body: RelinkRequest | None = None) -> dict[str, Any]:
        """Rebuild every cross-KG link from scratch (CSLS + Sinkhorn + lexical + structural). Runs as a job."""
        from app.kg_linker import build_cross_kg_links

        body = body or RelinkRequest()
        if not admin.embeddings_path.exists():
            raise HTTPException(status_code=409, detail="No embeddings file yet: embed entities first.")
        if any(j["kind"] == "relink" and j["status"] == "running" for j in admin.jobs.values()):
            raise HTTPException(status_code=409, detail="A relink job is already running.")
        job = admin.new_job("relink", body.model_dump())

        async def work() -> None:
            try:
                def locked() -> dict[str, Any]:
                    with admin._write_lock:
                        return build_cross_kg_links(
                            admin.db_path, admin.embeddings_path, body.max_per_entity, body.max_per_target_kg
                        )

                admin.finish_job(job, result=await asyncio.to_thread(locked))
            except Exception as exc:
                admin.finish_job(job, error=f"{type(exc).__name__}: {exc}")

        task = asyncio.create_task(work())
        background.add(task)
        task.add_done_callback(background.discard)
        return {"job": job}

    @router.get("/jobs/{job_id}")
    async def get_job(job_id: str) -> dict[str, Any]:
        job = admin.jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        return job

    @router.get("/sources")
    async def sources() -> dict[str, Any]:
        """Source files in the index with their triple counts (targets for mode 'sync')."""
        return {"sources": await run(admin.list_sources)}

    @router.get("/modes")
    async def modes() -> dict[str, Any]:
        from app.kg_admin import MODE_HELP

        return {"modes": list(MODES), "help": MODE_HELP}

    return router
