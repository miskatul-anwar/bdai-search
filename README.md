# BDAI Search

A Google-style Semantic Knowledge Graph search engine built exclusively over our indexed [`bike-csecu.com/knowledgegraph/`](https://bike-csecu.com/knowledgegraph/) data, featuring:

- **Exact, prefix, and fragment IRI matching** plus SQLite **FTS5** full-text ranking across entities, classes, properties, datasets, level members, and observations.
- **Zero-trace SSH-tunneled Ollama Gateway** exposing the remote lab Ollama instance locally on `127.0.0.1:11435` (default model: `qwen4:latest`) with strict `SERVER.md` compliance (temporary `SSH_ASKPASS`, no SSH keys installed, read-only model usage, automatic `keep_alive: 0` unload on shutdown).
- **Clean Google-style React + TypeScript UI** built with **Vite**, **Tailwind CSS v4**, **Radix/shadcn primitives**, **Framer Motion**, **GSAP**, **lucide-react**, and an interactive **Three.js** 3D neighborhood graph inside the Knowledge Panel.

---

## Project Structure

```text
entity-torch/
├── pyproject.toml          # uv-managed backend dependencies
├── uv.lock                 # locked dependency graph
├── .env.example            # SSH & Ollama config template
├── scripts/
│   ├── download_kg.py      # Resumable /knowledgegraph/ Turtle downloader
│   └── index_kg.py         # Streaming Turtle -> SQLite FTS5 indexer
├── app/
│   ├── config.py           # Environment config loader
│   ├── tunnel.py           # Zero-trace SSH -N -L tunnel manager
│   ├── ollama_client.py    # Async Ollama API proxy & AI overview/completions
│   ├── kg_store.py         # Hybrid IRI + FTS5 + 3D neighborhood graph store
│   └── main.py             # FastAPI app + SPA static serving
└── frontend/               # React + TypeScript + Vite + Tailwind + Three.js
```

---

## Quick Start

### 1. Backend Setup (`uv`)

```bash
uv sync
cp .env.example .env
# Edit .env with your SSH credentials for the lab Ollama host
```

### 2. Download & Index `/knowledgegraph/`

```bash
# Default MVP tier: all dimensions/ + all tbox.ttl + HouseByAdm5ResElectricity.ttl (~114 MB)
uv run python scripts/download_kg.py --tier standard

# Optional: download only schema + dimensions (~50 MB)
uv run python scripts/download_kg.py --tier core

# Optional: download ALL datasets (~6.3 GB)
uv run python scripts/download_kg.py --tier all

# Build SQLite + FTS5 index (cap observations per dataset file, or 0 for unlimited)
uv run python scripts/index_kg.py --max-observations-per-file 5000
```

The files are downloaded from `https://bike-csecu.com/knowledgegraph/`, but the index
publishes every IRI under `https://bdai.bike-csecu.com/knowledgegraph/` (override with
`--iri-base` or `KG_PUBLIC_IRI_BASE`). Literals are kept as they are.

### 3. Build Frontend

```bash
cd frontend
npm install
npm run build
cd ..
```

### 4. Run BDAI Search

```bash
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`.

For frontend hot-reload during development:

```bash
cd frontend && npm run dev   # proxies /api -> http://127.0.0.1:8000
```

---

## API Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/stats` | KG index stats and SSH Ollama tunnel status |
| `GET` | `/api/search?q=&kind=&limit=&offset=` | Hybrid IRI/FTS5 search over BIKE-CSECU KG |
| `GET` | `/api/suggest?q=&ai=true&model=` | Instant IRI prefix matches + Ollama query completions |
| `GET` | `/api/entity?iri=` | Full entity triples and 3D neighborhood graph payload |
| `GET` | `/api/triples?q=&limit=` | Triple search across subject/predicate/object |
| `POST` | `/api/ai/overview` | Grounded AI Overview synthesized by `qwen4:latest` from KG data only |
| `GET` | `/api/ollama/health` | SSH tunnel health and remote model availability |
| `GET` | `/api/ollama/models` | List models available on the remote Ollama server |
| `POST` | `/api/ollama/generate` | Proxy `/api/generate` through the SSH tunnel |
| `POST` | `/api/ollama/chat` | Proxy `/api/chat` through the SSH tunnel |
| `POST` | `/api/ollama/unload` | Unload a model (`keep_alive: 0`) from shared GPU VRAM |

> **Security Note:** Never commit `.env` or `SERVER.md`. Both are listed in `.gitignore`.

---

## Building KGs from raw files

`scripts/build_kg.py` turns tables, databases, maps, PDFs and photos into Turtle in the layout the
indexer reads, so they appear in the existing search page with no frontend change. Copy
[`examples/dataset.toml`](examples/dataset.toml), then:

```bash
uv run python scripts/build_kg.py path/to/dataset.toml --vision-model <model>  # raw files -> data/kg/datasets/<name>/
uv run python scripts/index_kg.py --max-observations-per-file 0                # -> SQLite + FTS5
uv run python scripts/embed_kg.py                                              # entity vectors
uv run python scripts/embed_passages.py                                        # document passages -> Qdrant
uv run python scripts/link_kgs.py                                              # cross-KG links
```

| Input | Becomes |
|---|---|
| CSV, Excel, SQL statistics | `qb:DataSet`, its structure, and one `qb:Observation` per row |
| CSV, Excel, SQL records | One entity per row, with links to existing members |
| Shapefile, GeoJSON, GeoPackage, KML | One entity per feature: geometry (WGS 84, simplified), area, `geo:sfWithin` |
| PDF, Word, text | Passages, tables and figures, each with its page and source file |
| Photos | Time, containing area, and a model description |

- **Nothing is guessed.** Unmatched names, a missing `.prj`, conflicting rows and unreadable pages are
  left out and listed in `data/kg/datasets/<name>/build.json`. `--strict` exits with status 2 if there are any.
- **Rebuilding replaces the whole dataset**, and only if the build succeeds. Datasets this tool did not
  make are never replaced. Model answers are cached, so reruns do not repeat them.
- **Scans need a vision model.** So do pages in Bijoy fonts (SutonnyMJ), whose text layer is not Unicode.
- **Observation cap:** `index_kg.py` keeps 5,000 observations per file unless told otherwise.
- **Admin edits** are wiped by a re-index; run `/api/kg-admin/changesets/replay` afterwards.
- **Vectors:** entities stay in `kg_embeddings.npz`; passages go to Qdrant. Set `QDRANT_URL` and start the
  server with `QDRANT__TELEMETRY_DISABLED=true`. Without Qdrant, passages are still found by keyword.

---

## KG Management (`/api/kg-admin`)

A token-protected section for feeding the knowledge graph from outside the batch scripts
(`app/kg_admin.py`, `app/kg_admin_api.py`). Set `KG_ADMIN_TOKEN` in `.env` to turn it on (no
token = every route answers 503), then send `Authorization: Bearer <token>` or
`X-KG-Admin-Token: <token>`.

**Input formats:** Turtle, N-Triples, N-Quads, TriG, N3, JSON-LD, RDF/XML, or a simple JSON form:

```json
{"entities": [{"iri": "bdai:dimensions/sex/abox/Sex#9", "label": "Other",
               "type": "qb4o:LevelMember",
               "properties": {"qb4o:memberOf": {"iri": "bdai:dimensions/sex/tbox#Sex"}}}]}
```

IRIs under `https://bike-csecu.com/knowledgegraph/` are rewritten to the public BDAI base, as in the indexer.

**Modes:**

| Mode | Effect |
|---|---|
| `merge` | Add the input triples to the existing web; never removes anything. |
| `patch` | For each (subject, predicate) in the input, replace the existing values. |
| `replace` | Replace each input subject's outgoing triples with exactly the input's (from every file). |
| `sync` | Make one source file's contribution (`source_file`) equal the input — the way to re-upload a new version of a `.ttl`. Other files' triples stay. |
| `delete` | Remove the input triples that exist. |

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/kg-admin/status` | Index counts, embeddings, recent changesets, jobs |
| `POST` | `/api/kg-admin/validate` | Parse and report issues (no type/label, unknown predicates, dangling links, blank nodes) |
| `POST` | `/api/kg-admin/diff` | Per-entity diff of what `mode` would change (labels/kinds before → after) |
| `POST` | `/api/kg-admin/compare` | Diff two KG documents against each other (no DB) |
| `POST` | `/api/kg-admin/apply` | Apply input as a changeset (`dry_run` = validate + diff only), then embed + link |
| `POST` | `/api/kg-admin/entity` | Create / update one entry from the simple JSON form (default `patch`) |
| `GET` | `/api/kg-admin/entity?iri=` | Raw triples with source files, incoming-link count, change history |
| `GET` | `/api/kg-admin/entity/export?iri=&format=` | One entry as Turtle / nt / json-ld / xml, ready to edit and re-apply |
| `DELETE` | `/api/kg-admin/entity?iri=&cascade=` | Remove an entry (and, with cascade, links pointing at it) |
| `GET` | `/api/kg-admin/changesets` | Change log (filter by `subject`) |
| `GET` | `/api/kg-admin/changesets/{id}` | One changeset with its add/remove ops |
| `POST` | `/api/kg-admin/changesets/{id}/revert` | Undo a changeset (409 if later changesets touch the same entities, unless `force`) |
| `POST` | `/api/kg-admin/changesets/replay` | Re-apply the log after a full re-index wiped admin edits |
| `GET` | `/api/kg-admin/sources` | Source files and triple counts (targets for `sync`) |
| `POST` | `/api/kg-admin/embed` | (Re-)embed given IRIs, or those missing a vector, and link them into the web |
| `POST` | `/api/kg-admin/relink` | Rebuild all cross-KG links with the full linker (background job) |
| `GET` | `/api/kg-admin/jobs/{id}` | Embedding / relink job status |

Changes are searchable as soon as a changeset commits. After a change, the touched entities are
embedded through the Ollama tunnel (a background job unless `wait_for_embedding`). They are written
into `kg_embeddings.npz` and linked to their nearest neighbours in *other* KG partitions
(`cross_kg_links`, method `incremental:cosine`). If the tunnel is down, the KG change still stands
and the job reports the error; retry it with `/embed`.

The change log lives in `KG_ADMIN_DB_PATH` (default `data/kg_admin.db`), apart from the index,
so it survives `scripts/index_kg.py`. Run `/changesets/replay` after a re-index to restore admin
edits. Blank nodes get new IDs on every parse, so diffs list them separately
(`blank_node_triples_*`): their churn is not a real change.

```bash
curl -s -X POST http://127.0.0.1:8000/api/kg-admin/apply \
  -H "Authorization: Bearer $KG_ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"content": "<https://bdai.bike-csecu.com/knowledgegraph/x#A> <http://www.w3.org/2000/01/rdf-schema#label> \"A\" .", "mode": "merge", "dry_run": true}'
```
