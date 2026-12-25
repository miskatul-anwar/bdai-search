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
│   ├── index_kg.py         # Streaming Turtle -> SQLite FTS5 indexer
│   └── index_observations.py # Dataset records -> compact store for calculations
├── app/
│   ├── config.py           # Environment config loader
│   ├── tunnel.py           # Zero-trace SSH -N -L tunnel manager
│   ├── ollama_client.py    # Async Ollama API proxy & AI overview/completions
│   ├── analytics.py        # Computed totals, rankings and comparisons over observations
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

# Optional: download single datasets by name
uv run python scripts/download_kg.py --dataset PopByAdm5ResSex PopByAdm5ResSexLiteracy

# Build SQLite + FTS5 index (cap observations per dataset file, or 0 for unlimited)
uv run python scripts/index_kg.py --max-observations-per-file 5000

# Load every downloaded dataset, in full, into the compact store that calculations use
uv run python scripts/index_observations.py

# Add or replace a single dataset later, without touching the main index
uv run python scripts/index_observations.py HouseByAdm5ResElectricity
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
| `GET` | `/api/entity/figures?iri=` | Totals for an area or category from every dataset |
| `GET` | `/api/triples?q=&limit=` | Triple search across subject/predicate/object |
| `POST` | `/api/ai/overview` | Grounded AI Overview synthesized by `qwen4:latest` from KG data only |
| `GET` | `/api/analytics/catalog` | Datasets, measures and levels that can be calculated on |
| `POST` | `/api/analytics/query` | Run a structured calculation (no AI needed) |
| `GET` | `/api/ollama/health` | SSH tunnel health and remote model availability |
| `GET` | `/api/ollama/models` | List models available on the remote Ollama server |
| `POST` | `/api/ollama/generate` | Proxy `/api/generate` through the SSH tunnel |
| `POST` | `/api/ollama/chat` | Proxy `/api/chat` through the SSH tunnel |
| `POST` | `/api/ollama/unload` | Unload a model (`keep_alive: 0`) from shared GPU VRAM, only if this app loaded it and nobody else has used it since |

> **Security Note:** Never commit `.env` or `SERVER.md`. Both are listed in `.gitignore`.

---

## Analytics

Questions such as "Which district has the most households with electricity?" are calculated, not
guessed (`app/analytics.py`):

1. The model turns the question into a plan: dataset, measure, grouping, filters.
2. The plan is checked against the catalog and computed by SQL over every matching record.
3. The model words the result. If its text contains a number that was not computed, it is replaced by
   a plain generated sentence. The table and caveats always come from the code.

`/api/ai/overview` and `/api/ai/followup` do this automatically and add an `analytics` field with the
rows. If no usable plan comes back, they give the normal search-grounded answer. Follow-ups about a
focused entity (`entity_iri`) always use the search-grounded answer.

```bash
curl -X POST http://127.0.0.1:8000/api/analytics/query -H "Content-Type: application/json" \
  -d '{"dataset": "HouseByAdm5ResElectricity", "group_by": ["ADM2"], "order": "asc", "limit": 5}'
```

Records are read from `data/observations.db` (`app/observations.py`), which holds each one as a row of
small integers, about 20 bytes instead of 4 KB in the main index. Changes made to single records
through `/api/kg-admin` don't reach it: correct the Turtle file and load that dataset again. A dataset
that is only in the main index is still used, from memory.

Two errors in the source files are corrected when loading (`MISCODED_DISTRICTS`): Sylhet's districts are
coded under Dhaka in `PopByAdm5ResLivpos`, and five Rangpur districts are listed twice in
`PopByAdm5ResSexLiteracy`. The Turtle files stay as published.

Limits: a dataset that is only in the main index gives incomplete totals if it was capped with
`--max-observations-per-file`. Text search doesn't list records that are only in the compact store,
but their pages open and areas link to them. Rates, forecasts and recommendations
are declined because the data has no overall totals or dates.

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
