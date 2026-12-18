# Cortex verification ledger

This ledger tracks the full autonomous audit requested on 2026-12-05. The goal
remains **incomplete** until live workflows and all remaining gates below pass.
Passing fixture tests do not establish live end-to-end success.

## Audit workflows

1. Infrastructure/API: backend startup, readiness, body/query/path validation,
   response contracts, local access boundaries, job SSE and unavailable services.
2. Frontend: production build, lint and Chromium interactions, including mobile,
   search detail hydration, content forms, chat SSE, graph and syllabus persistence.
3. AI/RAG: real ephemeral Chroma queries, synthesis validation, ingestion failure
   propagation, citations, context limits, PDF extraction and provider availability.
4. Security/performance: dependency advisories, XSS, SSRF, local API exposure,
   secrets patterns, cache bounds, event-loop blocking and batched plate counts.
5. Regression/E2E: independent rerun of the combined changes, workflow integration
   tests and server smoke checks. Live Supabase remains an external gate.

## Reproduced defects and fixes

- Stored/search HTML could execute scripts. The frontend renders safe text and
  controlled highlights; search now retrieves the full memory before opening it.
- Dashboard type/plate selections were ignored by the memory endpoint. Backend
  queries now enforce those filters with ownership checks.
- The syllabus index was missing, the empty dashboard CTA did nothing, graph
  filtering could leave stale nodes, and mobile navigation squeezed the content.
- EventSource connections leaked on unmount; chat lost a final SSE frame without
  a newline; clipboard failures could reject without handling.
- Chroma rejected multi-key metadata filters, and NumPy vector truth checks
  prevented clustering. Tests use an actual ephemeral Chroma collection.
- Jobs could complete without a valid summary/vector. Stage execution and failure
  handling now reflect actual processing results.
- Empty or unrelated retrieval could still invoke the chat model. RAG now refuses
  without sources; memory IDs disambiguate identical titles and citations.
- Deprecated/unavailable AI defaults failed live requests. The supported Gemini
  SDK and verified provider model defaults replace them, with environment overrides.
- Arbitrary web/media URLs could reach private networks. Downloads now validate
  DNS, pin public IPs, preserve TLS verification, validate every redirect and bound
  downloaded bytes. Local API Host/peer/Origin checks constrain service-role access.
- Validation errors could fail JSON encoding or expose input; upstream errors
  leaked internal details; readiness previously checked configuration alone.
- Plate count queries scaled per plate; processing occupied the API event loop;
  expired cache entries accumulated. These paths are bounded or moved off-loop.
- URL videos and uploaded files previously copied their entire contents into
  memory. Media now downloads and uploads in bounded chunks, retaining public
  DNS/redirect/TLS checks and removing partial output on failure. Downloads request
  identity encoding and reject compressed responses before decoding, so a
  compressed chunk cannot bypass the memory bound. Existing destination files
  are preserved; URL requests use a private temporary directory.
- SQL migration 007 used `tsvector` for a `plainto_tsquery` result. Corrected 007
  and added idempotent repair migration 009 for existing installations.
- CI skipped backend dependency installation and backend tests. It now executes
  backend regressions, browser tests, builds, lint and PostgreSQL search checks.
- A live web ingestion emitted an erroneous thumbnail error because web pages
  have no source binary. The thumbnail stage now returns the optional preview
  saved during URL ingestion. Both preview/no-preview regression cases pass.

## Verification commands

Latest combined results:

| Check | Evidence |
| --- | --- |
| Backend regression suite | 73 passed, no pytest warnings; independent rerun confirms all 73 |
| Chromium UI suite | 10 passed in the final independent serial run, no console or terminal warnings |
| Frontend build / ESLint | Pass; largest app/PDF viewer chunks 383.90/418.25 KB |
| Python black / isort / flake8 | Pass across backend source and tests |
| PostgreSQL migrations/search | Pass in isolated PGlite, migrations 001–009 |
| JavaScript advisory audit | Zero known vulnerabilities, including dev dependencies |
| Python dependency consistency | `pip check` passes |
| Python runtime advisory audit | Fails: five findings in Chroma 1.5.9, 145 dependencies audited |
| Live provider checks | Gemini embedding (3072 dimensions) and generation succeed; Groq inference succeeds |
| Live media extractors | Dec 6: 7/7 stages pass, including real image OCR, video-frame OCR, audio extraction and Groq transcription; synthetic fixtures removed |
| Live PDF workflow | First isolated live PDF passed extraction, synthesis, indexing, clustering/mapping and semantic/hybrid recall; RAG facts correct but citation unresolved, under investigation |
| Real server restart | Dec 6: OpenAPI 200 and health 200 with database/Chroma healthy; synthetic live workflow verification in progress |

The integration suite executes actual PDF extraction, ingestion orchestration,
Chroma indexing, clustering, relationship mapping, three search modes, cited chat
and saved syllabus reads. Its storage/database/provider interfaces are explicit
test fixtures. The backend smoke check uses the real configured dependencies but
does not write records while Supabase is unreachable.

From the root:

```powershell
pnpm lint
pnpm build
pnpm test
pnpm test:database
pnpm audit
apps/backend/venv/Scripts/python -m pytest apps/backend/tests -q
```

SQL checks run migrations 001–009 in an isolated PostgreSQL WASM engine (PGlite),
then exercise lexical recall, owner/type/plate/date filters, pagination, counts,
highlighting and cascading deletion. This verifies PostgreSQL execution, not a
deployed Supabase project's migration or storage policies.

## Outstanding completion gates

- Supabase connectivity has recovered as of Dec 6. Real read checks reach all six
  application tables and the four private storage buckets. Earlier local/public
  DNS failures are historical. The live lexical RPC now fails with PGRST202:
  `lexical_search_memories` is absent. Apply migration 009 in the Supabase SQL
  Editor; no database DSN, SQL management connection or CLI access token is
  configured here. API service-role keys do not provide SQL DDL execution.
- The first live PDF upload reproduced a foreign-key violation (23503):
  migration 008 is also absent. The app's fixed local UUID needs migration 008
  before normal ingestion can work. An isolated temporary Auth account is being
  used to test remaining pipeline behavior without modifying existing accounts.
- The first successful isolated PDF workflow found a real RAG citation issue:
  model facts were correct but its source label did not resolve into a source
  card. The RAG worker is reproducing the model's actual citation format. This
  gate remains failed until a production fix and live rerun pass.
- Verify every supported input (PDF, image, uploaded video, web URL, Instagram
  reel) through extraction, synthesis, embedding, retrieval and chat against live
  storage. Browser API fixtures cannot satisfy this requirement.
- Python's remaining findings are Chroma `PYSEC-2026-311` (reported twice),
  `PYSEC-2026-3813`, `PYSEC-2026-3814`, and `PYSEC-2026-3815`; no fixed versions
  are reported. These concern the Chroma HTTP server, while Cortex uses an
  embedded client. The audit preserves the findings and returns failure. CI's
  Python security gate therefore remains red.
- ESLint 9 emits an installation deprecation notice; the current React plugin
  declares support through ESLint 9. The Python audit tool also emits a warning
  recommending hashes for its resolved dependency inventory. The objective's
  absolute zero-terminal-warning gate is not achieved.
- The inspected active vector collection contains zero memories. Model guards
  now reject incompatible populated collections. The explicit reindex command
  is regression-tested to retain the previous index and preserve it on failure;
  no production reindex has been run.
- Absolute absence of hallucinations/security defects cannot be proven by finite
  tests; record tested behavior and remaining findings rather than asserting it.

The latest browser checks exercise all normal routes with no console errors and
verify Enter/Space interaction on dashboard cards, search results and graph
nodes. These controls previously lacked keyboard activation. The final
independent 10-test run passed after the decorative-control tweak.

The streaming regression cases verify pinned destinations, size/HTTP/redirect/
connection failures, preserved preexisting files, compressed-body rejection,
rolled and in-memory spooled uploads, and open-file handoff to storage. An
independent check against the installed storage3/HTTPX SDK observed multipart
chunks no larger than 64 KB. New live tests must complete before these isolated
results can be treated as evidence for live ingestion.

`apps/backend/live_media_check.py` generates a synthetic technical screenshot
and narrated MP4, then exercises the production image processor, Gemini video
frame processor, FFmpeg audio extraction, and configured Groq transcription.
The live run recovered expected fixture facts at every stage (7/7 pass). It
performs no database operations and removes its temporary fixtures. This proves
the real extraction services, while API upload/storage/indexing remains a
separate live workflow gate.

## Data and configuration handling

No credential values or memory contents are included in this report. A tracked-file
scan for Gemini/Groq/OpenAI keys, JWTs and private keys found zero matches. This is
a pattern scan of the current tracked files, not a complete Git-history secret audit.
Test stores and fixture data are isolated from the user's active vector database.
An empty audit-generated root Chroma directory was moved to
`C:\Users\harsh\AppData\Local\Temp\cortex-empty-audit-chroma-20261205`.
Incomplete pip-install leftovers were preserved under
`C:\Users\harsh\AppData\Local\Temp\cortex-package-backup-8013824fecec45459c5169c2b6e5da8e`.
Unused `sentence-transformers`/`torch` were removed from declarations and the
project virtual environment; they remain recoverable by reinstalling.
