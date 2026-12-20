# Entity-Torch

A Google-style Semantic Knowledge Graph search engine for [`bike-csecu.com/knowledgegraph/`](https://bike-csecu.com/knowledgegraph/), featuring:

- **Exact, prefix, and fragment IRI matching** plus SQLite **FTS5** full-text ranking across entities, classes, properties, datasets, level members, and observations.
- **Zero-trace SSH-tunneled Ollama Gateway** exposing the remote lab Ollama instance locally on `127.0.0.1:11435` (default model: `flint:latest`) with strict `SERVER.md` compliance (temporary `SSH_ASKPASS`, no SSH keys installed, read-only model usage, automatic `keep_alive: 0` unload on shutdown).
- **Wikidata Enrichment** in both search results and the right-hand Knowledge Panel (Q-ID, description, Wikipedia link, Wikimedia Commons thumbnail).
- **Modern React + TypeScript UI** built with **Vite**, **Tailwind CSS v4**, **shadcn/ui** (Radix primitives), **Aceternity-style Spotlight & Shimmer cards**, **Framer Motion**, **GSAP**, **lucide-react**, and interactive **Three.js** visualizations (Home constellation lattice + Knowledge Panel 3D neighborhood graph).

---

## Project Structure

```text
entity-torch/
├── pyproject.toml          # uv-managed backend dependencies
├── uv.lock                 # locked dependency graph
├── .env.example            # SSH & Ollama config template
├── scripts/
│   ├── download_kg.py      # Resumable /knowledgegraph/ Turtle downloader
│   └── index_kg.py         # O(1)-memory streaming Turtle -> SQLite FTS5 indexer
├── app/
│   ├── config.py           # Environment config loader
│   ├── tunnel.py           # Zero-trace SSH -N -L tunnel manager
│   ├── ollama_client.py    # Async Ollama API proxy & AI overview/completions
│   ├── kg_store.py         # Hybrid IRI + FTS5 + 3D neighborhood graph store
│   ├── wikidata.py         # Cached async Wikidata API client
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

### 3. Build Frontend

```bash
cd frontend
npm install
npm run build
cd ..
```

### 4. Run Entity-Torch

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
| `GET` | `/api/search?q=&kind=&limit=&offset=` | Hybrid IRI/FTS5 KG search + Wikidata results |
| `GET` | `/api/suggest?q=&ai=true&model=` | Instant IRI prefix matches + Ollama query completions |
| `GET` | `/api/entity?iri=` | Full entity triples, 3D graph payload, and Wikidata enrichment |
| `GET` | `/api/triples?q=&limit=` | Triple search across subject/predicate/object |
| `GET` | `/api/wikidata?q=` | Direct Wikidata entity search |
| `POST` | `/api/ai/overview` | Grounded AI Overview synthesized by `flint:latest` |
| `GET` | `/api/ollama/health` | SSH tunnel health and remote model availability |
| `GET` | `/api/ollama/models` | List models available on the remote Ollama server |
| `POST` | `/api/ollama/generate` | Proxy `/api/generate` through the SSH tunnel |
| `POST` | `/api/ollama/chat` | Proxy `/api/chat` through the SSH tunnel |
| `POST` | `/api/ollama/unload` | Unload a model (`keep_alive: 0`) from shared GPU VRAM |

> **Security Note:** Never commit `.env` or `SERVER.md`. Both are listed in `.gitignore`.
