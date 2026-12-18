# Cortex: Personal AI Memory Engine

Cortex is a personal AI memory engine designed to cure scroll fatigue. It automatically ingests internet content, extracts text/audio/OCR data, synthesizes structured summaries, and groups them intelligently.

## Architecture

- **Frontend**: React 18 (JavaScript/JSX), Vite, Tailwind CSS. Focuses on Warm Editorial Minimalism.
- **Backend**: Python 3.11+, FastAPI. Handles asynchronous event routing, ingestion workflows, and processing.
- **Extension**: Chrome Extension (MV3), React.
- **Relational DB**: Supabase (PostgreSQL).
- **Vector DB**: ChromaDB.
- **AI Inference**: Gemini for synthesis, vision and embeddings; Groq for chat and learning paths.

The application currently runs in local single-user mode. The backend accepts
loopback clients only; run it bound to `127.0.0.1`. The Chrome extension is a
scaffold and is not part of the runnable application yet.

## Local Setup

This project uses `pnpm` and Turborepo for monorepo management.

### Prerequisites
- Node.js (22.12+)
- pnpm (v12+)
- Python (3.11+)
- FFmpeg/ffprobe, Tesseract, and libmagic (Linux)

### Installation

1. Install Node dependencies:
   ```bash
   pnpm install
   ```

2. Install backend dependencies in a virtual environment:
   ```powershell
   cd apps/backend
   python -m venv venv
   ./venv/Scripts/python -m pip install -c security-constraints.txt -e ".[dev]"
   cd ../..
   ```

3. Setup environment variables:
   Use `.env.example` as the inventory. Set backend credentials in
   `apps/backend/.env` and frontend variables in `apps/frontend/.env`.
   The backend requires a reachable Supabase project, service role key, Gemini
   key and Groq key for the full workflow. Apply `supabase/migrations` in numeric
   order and configure the private storage buckets described in
   `supabase/setup_notes.sql`.
   ```bash
   cp .env.example apps/backend/.env
   ```

### Running the Apps

Start the frontend:
```bash
pnpm dev
```

Start the backend separately from `apps/backend`:
```powershell
./venv/Scripts/python main.py
```

`GET http://127.0.0.1:8000/api/health` checks database and Chroma readiness,
returning HTTP 503 when a dependency is unavailable.

### Linting & Formatting

Run linters across all projects:
```bash
pnpm lint
```

Run tests:
```bash
pnpm --filter frontend exec playwright install chromium
pnpm test
```

Run backend regression tests from `apps/backend`:
```powershell
./venv/Scripts/python -m pytest -q
```

Install with `security-constraints.txt` to retain the audited dependency floors.
Run `python audit_runtime.py` from the backend to audit its declared runtime
dependency closure. Known unpatched Chroma advisories currently keep that gate
failing; the audit does not ignore them.

Embedding collections record their model. If an existing populated collection
predates that metadata or uses a different model, stop the backend, run
`python reindex_embeddings.py` to review the plan, then add `--apply` to build the
replacement index. The old collection is retained as a backup. Restart the
backend after the migration.

Browser tests use controlled API fixtures; backend tests use isolated provider
and database boundaries plus real ephemeral Chroma collections. These checks do
not establish live provider availability or successful Supabase migrations.
