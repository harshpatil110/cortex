# Cortex — Personal AI Memory Engine

> Save everything you scroll past. Cortex ingests it, understands it, and gives it back when you ask.

Cortex is a personal AI memory engine built to cure scroll fatigue. Instead of
bookmarking reels, articles, PDFs, screenshots and videos you will never open
again, you send them to Cortex. It extracts the text, audio and images inside
them, synthesises a structured summary (title, abstract, takeaways, code
blocks, tags, difficulty, tech stack), embeds the result into a vector store,
and groups related memories into topic clusters called **Plates**. From there
you can search your memory semantically, explore it as a knowledge graph,
chat with it (RAG), or turn a set of memories into a step-by-step learning
syllabus.

Cortex is a **local, single-user application**: there is no login step. The
frontend and backend share one hardcoded local user, and every query is scoped
to that user. It is designed to run on your own machine against your own
Supabase project.

---

## Table of Contents

- [Key Features](#key-features)
- [How It Works](#how-it-works)
- [Architecture](#architecture)
- [Tech Stack](#tech-stack)
- [Repository Structure](#repository-structure)
- [Prerequisites](#prerequisites)
- [Local Setup](#local-setup)
- [Environment Variables](#environment-variables)
- [Running the Apps](#running-the-apps)
- [API Reference](#api-reference)
- [Database](#database)
- [Scripts](#scripts)
- [Project Status](#project-status)
- [Contributing](#contributing)
- [License](#license)

---

## Key Features

### Ingestion — throw content in, get a memory out

- **Instagram reels** — paste a reel URL; Cortex downloads it with `yt-dlp`
  (falling back to a headless Playwright scrape), extracts the audio with
  FFmpeg, transcribes it, and synthesises a summary.
- **Web pages** — paste any URL; the article text is extracted with
  Trafilatura (Playwright + BeautifulSoup fallback for JS-heavy pages).
- **File uploads** — PDFs, images (PNG/JPEG/WebP) and MP4 videos, with
  per-type size limits enforced server-side (20 MB images, 500 MB video).
- **Asynchronous processing** — ingestion returns `202 Accepted` immediately
  with a `job_id`; progress is tracked in the database and streamed to the UI
  over Server-Sent Events, so you watch each stage complete in real time.
- **Thumbnails** — generated during processing and served back through
  short-lived signed URLs.

### Extraction pipeline

Each content type has a dedicated processor:

| Content type | Extraction |
|---|---|
| Video / reel | FFmpeg audio extraction → Whisper transcription (local `faster-whisper` or Groq `whisper-large-v3`) |
| PDF | PyMuPDF text extraction, Tesseract OCR fallback for scanned pages |
| Image / screenshot | Tesseract OCR when the image is text-dense, Gemini Vision otherwise |
| Web page | Trafilatura main-content extraction, Playwright fallback |

### AI synthesis

Raw extracted text is passed through an LLM with a strict JSON schema prompt
(`apps/backend/prompts/synthesis_prompt.txt`), producing a structured memory:

- `title`, `abstract`, `takeaways[]`
- `code_blocks[]` (language, code, description) — snippets are pulled out of
  the content so you can copy them later
- `tags[]`, `difficulty` (beginner / intermediate / advanced), `tech_stack[]`

Synthesis runs on **Google Gemini** (`gemini-1.5-flash`) by default, with a
local **Ollama** fallback if Gemini is not configured.

### Plates — automatic topic clustering

Every new memory is embedded and compared (cosine similarity) against your
existing Plates. If it fits one, it joins it; if not, Cortex creates a new
Plate and asks Gemini to name it from the memory's tags. Your library
organises itself — no manual folders.

### Search — hybrid, not just keywords

`GET /api/search` supports three modes:

- **`hybrid`** (default) — semantic vector search over ChromaDB combined with
  lexical full-text search in Postgres, with in-process TTL caching.
- **`semantic`** — pure embedding similarity.
- **`lexical`** — Postgres full-text search via the `lexical_search_memories`
  RPC (migration `007`).

Results can be filtered by content type, Plate, and date range.

### Chat with your memory (RAG)

Ask questions in natural language; Cortex retrieves the most relevant
memories from ChromaDB, builds a cited context, and streams the answer token
by token over SSE. Chat completions run on **Groq**
(`llama-3.1-8b-instant` via Groq's OpenAI-compatible API). Answers reference
their source memories so you can jump back to the original.

### Knowledge graph

Memories and their extracted entity relationships are rendered as an
interactive D3 force-directed graph (`/graph`), so you can see how topics in
your library connect.

### Syllabus generator

Select a set of memories and a topic title; Cortex generates an ordered,
step-by-step learning path from them (Groq) and stores it for later revisits
(`/syllabus`, `/syllabus/:id`).

### Frontend

A React 18 + Vite + Tailwind CSS 4 single-page app in a warm editorial style,
with pages for the landing screen, dashboard, search, memory detail, graph,
chat and syllabus, plus an add-content panel with drag-and-drop upload
(`react-dropzone`) and live ingestion-job progress.

---

## How It Works

```text
  You save something                Cortex processes it              You get it back
 ────────────────────              ─────────────────────            ─────────────────
  Reel URL ──────┐                 ┌─ scrape / download             Search (hybrid)
  Web URL ───────┤   POST          ├─ extract text/audio/OCR        Chat (RAG, cited)
  PDF / image /  ├── /api/ingest ──┤─ transcribe (Whisper)          Knowledge graph
  video upload ──┘   (202 + job)   ├─ synthesise (Gemini/Ollama)    Plates (clusters)
                                   ├─ embed (Gemini) → ChromaDB     Syllabus paths
                                   ├─ cluster into a Plate
                                   └─ store in Supabase Postgres
                                        + Storage buckets
```

1. **Ingest** — the API validates the upload/URL, stores the raw file in
   Supabase Storage, creates a `user_memories` row and a `job_tracking` row,
   and queues background processing.
2. **Extract** — the matching processor pulls raw text out of the content
   (transcription, OCR, article extraction).
3. **Synthesise** — an LLM turns raw text into the structured summary schema.
4. **Embed & index** — the summary is embedded with Gemini
   (`models/gemini-embedding-2`) and written to a local persistent ChromaDB
   collection; Postgres full-text indexing covers lexical search.
5. **Cluster** — the memory is assigned to an existing Plate or seeds a new
   one.
6. **Retrieve** — search, chat, graph and syllabus endpoints read from
   Postgres + ChromaDB and return enriched cards with signed thumbnail URLs.

Job progress is written to `job_tracking` at every stage and pushed to the
browser via `GET /api/jobs/{job_id}/stream` (SSE).

---

## Architecture

Cortex is a pnpm + Turborepo monorepo with three workspaces under `apps/`:

```mermaid
flowchart LR
    subgraph Client
        FE["apps/frontend<br/>React 18 · Vite · Tailwind 4"]
        EXT["apps/extension<br/>Chrome MV3 (scaffold)"]
    end

    subgraph Server["apps/backend — FastAPI (Python 3.11+)"]
        API["Routers<br/>ingest · search · memories · plates<br/>graph · chat · syllabus · jobs"]
        PIPE["Ingestion pipeline<br/>scrapers → processors → synthesis"]
        SVC["Services<br/>embedding · clustering · RAG · search"]
    end

    subgraph Data
        PG[("Supabase Postgres<br/>memories · plates · jobs<br/>relationships · syllabi")]
        ST[("Supabase Storage<br/>pdfs · screenshots<br/>raw-media · thumbnails")]
        CH[("ChromaDB<br/>local persistent vectors")]
    end

    subgraph AI["AI providers"]
        GEM["Google Gemini<br/>synthesis · embeddings · vision · plate naming"]
        GROQ["Groq<br/>chat · syllabus · Whisper (optional)"]
        LOCAL["Local<br/>faster-whisper · Ollama fallback · Tesseract OCR"]
    end

    FE -->|REST + SSE| API
    API --> PIPE --> SVC
    SVC --> PG
    PIPE --> ST
    SVC --> CH
    PIPE --> GEM
    PIPE --> LOCAL
    SVC --> GROQ
```

**Design notes**

- **Single-user local mode.** Auth is intentionally bypassed: the backend
  returns one hardcoded local user ID (`apps/backend/middleware/auth.py`) that
  matches the frontend's hardcoded user
  (`apps/frontend/src/contexts/AuthContext.jsx`). Because that user does not
  exist in Supabase `auth.users`, migration `008_drop_user_id_fk.sql` drops
  the `user_id` foreign keys. **Do not expose this backend to the internet
  as-is** — anyone who can reach it can read and write your memory.
- **Background jobs, not a queue.** Processing runs in FastAPI
  `BackgroundTasks` with stage updates persisted to `job_tracking`; there is
  no external broker to operate.
- **Local vector store.** ChromaDB runs embedded with a persistent on-disk
  path (`CHROMA_PERSIST_PATH`), so embeddings never leave your machine.
- **Provider fallbacks.** Synthesis falls back Gemini → Ollama; transcription
  is local `faster-whisper` or Groq; image understanding is Tesseract or
  Gemini Vision depending on text density; scrapers fall back to Playwright.

---

## Tech Stack

| Layer | Technology |
|---|---|
| Frontend | React 18 (JSX), Vite 5, React Router 7, TanStack Query 5, Tailwind CSS 4, D3 7, Axios, Lucide icons, react-markdown, react-pdf, react-dropzone |
| Backend | Python 3.11+, FastAPI, Uvicorn, Pydantic 2, sse-starlette |
| Database | Supabase (PostgreSQL) with Row Level Security enabled on all tables |
| File storage | Supabase Storage buckets: `pdfs`, `screenshots`, `raw-media`, `thumbnails` |
| Vector store | ChromaDB (local persistent client) |
| Embeddings | Google Gemini (`models/gemini-embedding-2`) |
| LLM — synthesis / vision / clustering | Google Gemini (`gemini-1.5-flash`), Ollama fallback |
| LLM — chat / syllabus | Groq (`llama-3.1-8b-instant`) via OpenAI-compatible API |
| Transcription | `faster-whisper` (local) or Groq `whisper-large-v3` |
| Scraping / extraction | yt-dlp, Playwright, Trafilatura, BeautifulSoup4, PyMuPDF, Pillow, Tesseract OCR, FFmpeg |
| Monorepo | pnpm workspaces + Turborepo, Husky + lint-staged, Prettier, ESLint, Black, isort, flake8 |
| CI | GitHub Actions (lint + test on pull requests to `main`) |

---

## Repository Structure

```text
cortex/
├── apps/
│   ├── frontend/               # React 18 + Vite + Tailwind SPA
│   │   └── src/
│   │       ├── pages/          # Landing, Dashboard, Search, MemoryDetail,
│   │       │                   #   Graph, Chat, Syllabus
│   │       ├── components/     # MemoryCard, PlateCard, KnowledgeGraph,
│   │       │                   #   AddContentPanel, layout/, ui/
│   │       ├── hooks/          # useMemories, useSearch, useChat,
│   │       │                   #   usePlates, useIngestionJob
│   │       ├── contexts/       # AuthContext (hardcoded local user)
│   │       └── lib/            # api.js (Axios client), utils
│   ├── backend/                # FastAPI service
│   │   ├── main.py             # App entrypoint, CORS, routers, /api/health
│   │   ├── routers/            # ingest, search, memories, plates,
│   │   │                       #   graph, chat, syllabus, jobs
│   │   ├── services/
│   │   │   ├── scrapers/       # instagram_scraper, web_scraper
│   │   │   ├── processors/     # video, audio, pdf, image, synthesis
│   │   │   └── *.py            # ingestion, embedding, clustering, rag,
│   │   │                       #   search, storage, syllabus, thumbnail,
│   │   │                       #   transcription, vision, cache, pdf
│   │   ├── schemas/            # Pydantic request/response models
│   │   ├── middleware/         # auth.py (local single-user)
│   │   ├── prompts/            # synthesis_prompt.txt
│   │   └── pyproject.toml      # Python dependencies & tooling config
│   └── extension/              # Chrome MV3 extension — scaffold only (see Status)
├── supabase/
│   ├── migrations/             # 001–008 SQL migrations
│   └── setup_notes.sql
├── .github/workflows/ci.yml    # CI: lint + test
├── .env.example                # Environment variable template
├── package.json                # Root scripts (turbo dev/build/lint/test)
├── pnpm-workspace.yaml
└── turbo.json
```

---

## Prerequisites

- **Node.js 18+** and **pnpm 8+**
- **Python 3.11+**
- **FFmpeg** on your `PATH` (audio extraction from video/reels)
- **Tesseract OCR** (image/PDF OCR; on Windows the default install path
  `C:\Program Files\Tesseract-OCR\` is auto-detected)
- A **Supabase project** (free tier is fine) — Postgres + Storage
- A **Google Gemini API key** (synthesis, embeddings, vision)
- A **Groq API key** (chat, syllabus generation, optional transcription)
- Optional: **Ollama** running locally (synthesis fallback),
  **Playwright browsers** (`playwright install`) for scraper fallbacks

---

## Local Setup

### 1. Clone and install Node dependencies

```bash
git clone https://github.com/harshpatil110/cortex.git
cd cortex
pnpm install
```

### 2. Install backend dependencies

The backend is a plain Python package defined in `apps/backend/pyproject.toml`:

```bash
cd apps/backend
python -m venv .venv
# Windows: .venv\Scripts\activate   |   macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
playwright install   # browser binaries for scraper fallbacks
cd ../..
```

### 3. Create the Supabase schema

In your Supabase project's SQL editor (or via the Supabase CLI), run the
migrations in `supabase/migrations/` **in order**, `001` through `008`.
Migration `008_drop_user_id_fk.sql` is required — without it, inserts fail
with a foreign-key violation because the local user is not a Supabase Auth
user.

Then create four **Storage buckets**: `pdfs`, `screenshots`, `raw-media`,
and `thumbnails`.

### 4. Configure environment variables

Copy the template and fill in your own values (see the table below for what
each variable does):

```bash
cp .env.example .env
```

> ⚠️ Never commit a filled-in `.env`. Only `.env.example` (with placeholder
> values) belongs in git.

---

## Environment Variables

Defined in `.env.example`. Frontend variables are read by Vite
(`apps/frontend/.env`); backend variables are loaded by the FastAPI app
(`apps/backend/.env`).

### Frontend

| Variable | Purpose |
|---|---|
| `VITE_API_BASE_URL` | Base URL of the FastAPI backend (default `http://localhost:8000`) |
| `VITE_FRONTEND_URL` | Public URL of the frontend; also used by the backend to allow the CORS origin (default `http://localhost:5173`) |

### Backend

| Variable | Purpose |
|---|---|
| `SUPABASE_URL` | Your Supabase project URL |
| `SUPABASE_ANON_KEY` | Supabase anon (public) key |
| `SUPABASE_SERVICE_ROLE_KEY` | Supabase service-role key used by the backend for storage/DB access — keep secret |
| `GEMINI_API_KEY` | Google Gemini API key (synthesis, embeddings, vision, plate naming) |
| `GROQ_API_KEY` | Groq API key (chat, syllabus, optional Whisper transcription) |
| `LLM_PROVIDER` | Synthesis provider: `gemini` (default) or `ollama` |
| `WHISPER_PROVIDER` | Transcription provider: `local` (faster-whisper) or `groq` |
| `WHISPER_MODEL` | Local Whisper model size, e.g. `medium.en` |
| `CHROMA_PERSIST_PATH` | Directory where ChromaDB persists vectors on disk |
| `PROXY_LIST` | Optional comma-separated proxies for scrapers |
| `OLLAMA_BASE_URL` | Ollama endpoint for the synthesis fallback (default `http://localhost:11434`) |
| `INSTAGRAM_COOKIES_PATH` | Optional path to a cookies file for Instagram scraping |

---

## Running the Apps

Cortex runs as two processes: the FastAPI backend and the Vite frontend.

**Backend** (http://127.0.0.1:8000, interactive docs at `/docs`):

```bash
cd apps/backend
python main.py
# or: uvicorn main:app --host 127.0.0.1 --port 8000
```

**Frontend** (http://localhost:5173):

```bash
pnpm --filter frontend dev
```

Or start the frontend through Turborepo from the repo root:

```bash
pnpm dev
```

> Note: `pnpm dev` only starts workspaces that define a `dev` script — today
> that is the frontend. The Python backend is not a pnpm workspace package,
> so start it separately as shown above. The Chrome extension is currently a
> scaffold with no runnable entry files (see [Project Status](#project-status)).

Verify the backend is up:

```bash
curl http://127.0.0.1:8000/api/health
# {"api":"ok","database":"ok","chromadb":"ok"}
```

---

## API Reference

All endpoints are served by FastAPI under `/api`. In local single-user mode
no `Authorization` header is required. Interactive OpenAPI docs are available
at `http://127.0.0.1:8000/docs` while the backend is running.

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/health` | Health check: API, Supabase config, ChromaDB ping |
| `POST` | `/api/ingest/file` | Upload a PDF / image / MP4 (multipart). Returns `202` with `job_id` + `memory_id` |
| `POST` | `/api/ingest/url` | Ingest a URL — `content_type` is `instagram_reel` or `web_page`. Returns `202` with `job_id` + `memory_id` |
| `GET` | `/api/jobs/{job_id}` | Current status/stage of an ingestion job |
| `GET` | `/api/jobs/{job_id}/stream` | SSE stream of job progress until completion/failure |
| `GET` | `/api/memories` | List memories (enriched with signed thumbnail/media URLs) |
| `GET` | `/api/memories/{memory_id}` | Single memory detail |
| `GET` | `/api/search?q=…` | Search memories. Params: `mode` (`hybrid`/`semantic`/`lexical`), `limit`, `offset`, `content_type`, `plate_id`, `date_from`, `date_to` |
| `GET` | `/api/plates` | List Plates with memory counts |
| `GET` | `/api/plates/{plate_id}` | Single Plate detail |
| `GET` | `/api/graph` | Knowledge-graph nodes + edges for the D3 visualisation |
| `POST` | `/api/chat` | RAG chat over your memories; streams the answer as SSE. Body: `{ "messages": [...], "user_message": "..." }` |
| `POST` | `/api/syllabus` | Generate a learning path. Body: `{ "memory_ids": [...], "topic_title": "..." }` |
| `GET` | `/api/syllabus` | List generated syllabi |
| `GET` | `/api/syllabus/{syllabus_id}` | Single syllabus detail |

Errors are returned in a consistent envelope:
`{ "error": "<CODE>", "message": "<detail>" }` (validation errors return
`422` with a `details` array). Internal error details are logged server-side
and never leaked to clients.

---

## Database

Schema lives in `supabase/migrations/` and is applied in order:

| Migration | What it creates |
|---|---|
| `001_user_memories.sql` | `user_memories` — one row per ingested memory (content type, source, AI summary, …) |
| `002_entity_relationships.sql` | `entity_relationships` — graph edges between memories/entities |
| `003_learning_paths.sql` | `generated_learning_paths` — generated syllabi |
| `004_plates.sql` | `plates` — topic clusters |
| `005_memory_plates.sql` | `memory_plates` — memory ↔ Plate membership (composite PK) |
| `006_job_tracking.sql` | `job_tracking` — ingestion job status/stages |
| `007_lexical_search_rpc.sql` | `lexical_search_memories()` Postgres function for full-text search |
| `008_drop_user_id_fk.sql` | Drops `user_id` FKs to `auth.users` (required for local single-user mode) |

Row Level Security is enabled on every table. Embeddings live outside
Postgres, in the local ChromaDB store at `CHROMA_PERSIST_PATH`; raw files and
thumbnails live in the Supabase Storage buckets listed in
[Local Setup](#local-setup).

---

## Scripts

From the repo root (Turborepo fans out to workspaces that define the script):

| Command | What it does |
|---|---|
| `pnpm dev` | Start workspace dev servers (frontend today) |
| `pnpm build` | Build workspaces (`dist/**` outputs) |
| `pnpm lint` | ESLint across JS/JSX workspaces |
| `pnpm test` | Workspace test scripts (currently placeholders — see Status) |

Backend quality tools (configured in `apps/backend/pyproject.toml`, enforced
in CI and via lint-staged):

```bash
black apps/backend
isort apps/backend
flake8 apps/backend
pytest apps/backend   # test_rag.py
```

CI (`.github/workflows/ci.yml`) runs on pull requests to `main`: Node 18 +
pnpm 8, Python 3.11, JS lint, Black/isort/flake8 checks, and `pnpm turbo run
test`.

---

## Project Status

Cortex is an actively developed personal project. Honest state of the pieces:

- ✅ **Frontend, backend, ingestion pipeline, search, chat, graph, plates and
  syllabus** are implemented and wired end to end.
- 🚧 **Chrome extension is a scaffold only.** `apps/extension/` contains a
  Manifest V3 `manifest.json` and package metadata, but the entry files it
  references (`index.html`, `src/background.js`) do not exist yet, so it
  cannot be loaded or built. See `apps/extension/README.md`.
- 🚧 **Auth is bypassed** for local single-user use (hardcoded local user on
  both sides). Multi-user Supabase JWT auth was removed; re-adding it is
  future work. Do not deploy the backend publicly in this state.
- 🚧 **Tests are minimal.** Frontend/extension `test` scripts are placeholders
  that echo "No tests configured"; the backend has a single `test_rag.py`.
- 🚧 **No deployment config** is included — Cortex is meant to run locally.

---

## Contributing

This is a personal project, but issues and pull requests are welcome.

1. Fork the repo and create a feature branch.
2. Keep the existing style: Prettier + ESLint for JS/JSX, Black + isort +
   flake8 for Python (Husky/lint-staged will check staged files).
3. Make sure `pnpm lint` and the backend formatters pass — CI enforces them
   on pull requests to `main`.
4. Never commit real API keys or a filled-in `.env`; use `.env.example`
   placeholders only.

---

## License

No license file is present in this repository, so no license is granted by
default. All rights reserved by the author unless a license is added later.
