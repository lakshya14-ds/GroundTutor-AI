# GroundTutor AI

GroundTutor turns PDFs, pasted notes, and web pages into conceptual practice in English and Hindi. The study workspace grades typed answers, answers questions about the active source, and opens exact citations at the PDF page or extracted passage. See the official [Edvinci PS-01 brief](https://www.edvinci.com/hackathons/edvinci-ai-hackathon-2026/problems/1) and the [agent handoff](agent.md).

## Project documentation

| Guide | Use it for |
| --- | --- |
| [PRD](PRD.md) | Learner requirements, acceptance conditions, and feature readiness |
| [Architecture](ARCHITECTURE.md) | Components, request flows, and service boundaries |
| [Code style](CODE_STYLE.md) | Conventions for Python, SQL, TypeScript, and React |
| [Database](DATABASE.md) | Schema, storage, relationships, and migrations |
| [Design system](DESIGN%20SYSTEM.md) | Visual tokens, components, and accessible interaction patterns |
| [Security](SECURITY.md) | Auth, isolation, confidential data, and grounding controls |
| [Testing](TESTING.md) | Local checks, hosted gates, and browser acceptance |

See [AGENTS.md](AGENTS.md) for the iteration workflow and [agent.md](agent.md) for ownership, recorded verification, and remaining work.

## Run locally

Use Node.js 22.13 or newer, npm, Python 3.12+, and uv. Run these commands from the repository root. In PowerShell, use `npm.cmd` if your execution policy blocks `npm.ps1`.

```powershell
npm ci
uv sync --project apps/api --locked
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Run each server in a separate terminal.

```powershell
npm run dev
```

```powershell
uv run --directory apps/api uvicorn app.main:app --reload --port 8000
```

Open [the web app](http://localhost:3000), [the API health route](http://127.0.0.1:8000/health), or [the API docs](http://127.0.0.1:8000/docs). Health returns `{"status":"ok"}` and verifies FastAPI liveness.

To exercise the workspace, apply the foundation and retrieval migrations, enable anonymous sign-ins, set the Supabase credentials and `META_API_KEY`, and provision the ONNX weights below. Select **Start studying**, import material, choose a topic and question type, and submit an answer. Use **Tutor language** to start an English or Hindi session for the same material. Click a page or paragraph under **Original source evidence** to open it. **Ask the source** uses the active document.

The browser defaults to `http://127.0.0.1:8000`. Set `NEXT_PUBLIC_API_URL` in `apps/web/.env.local` or the frontend build environment for a different API origin, and include the frontend's origin in the API's `CORS_ORIGINS`.

Open **Mastery** to review scored topics and start targeted practice, or **Due reviews** to complete scheduled 1/3/7-day reviews for weak topics. A topic becomes weak after two scores below 60, including numeric zero, and schedules its first review 1 day later. Ungraded answers do not count. During a due review, scoring 60 or higher advances the cadence (`1 -> 3 -> 7` days, staying at 7 days thereafter), while scoring below 60 resets the next check to 1 day. Use **Delete material** on a selected source to permanently remove the source and its study history.

```powershell
npm run lint
npm test
npm run build
npm run test:e2e
```

`npm test` runs web type checking and the API's offline Pytest suite (`apps/api/tests`, including security isolation, SSRF, untrusted-file, failure-seam, and rate-limit tests). `npm run test:e2e` runs deterministic Playwright Chromium browser regression against the built Next.js frontend and loopback test servers at desktop (`1440 px`) and mobile (`390 px`, `320 px`) widths (requires Chromium installed once via `uv run --directory apps/api playwright install chromium`). Ordinary PR CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs lint, typecheck, offline Pytest, `scripts.check_ingestion`, `npm run build`, and `npm run test:e2e` with zero hosted credentials.

## Supabase foundation

Use PostgreSQL 17 and the versioned migration in `supabase/migrations`. To reproduce it on a clean local Supabase stack, run the following from the repository root with Docker running.

```powershell
npx supabase@3.6.0 start
npx supabase@3.6.0 db reset --local
```

For a new hosted project, apply the migrations with `npx supabase@3.6.0 db push` after linking the correct project, then enable **Allow anonymous sign-ins** under **Authentication → Sign In / Providers**. The repo enables anonymous sign-in for local Supabase in `supabase/config.toml`. Set the project's API origin and publishable key as `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY` in the ignored `.env`. Use `CORS_ORIGINS` to set a comma-separated list of explicit browser origins. Rate limits default on (`RATE_LIMIT_ENABLED=1`) with spoof-resistant proxy header handling (`TRUST_PROXY_HEADERS=0` locally, automatically enabled when `RENDER` is set).

Clients obtain the public Supabase URL and publishable key from `GET /auth/config`, sign in anonymously through Supabase Auth, and send the learner access token as `Authorization: Bearer <token>` to FastAPI. `GET /auth/session` confirms the learner identity. [Supabase anonymous sign-ins](https://supabase.com/docs/guides/auth/auth-anonymous)

| Routes | Current behavior |
| --- | --- |
| `POST /documents` | Creates a pending study source from JSON. Send `title`, `kind`, and `text`, `url`, `content_base64` for PDF, or `content_base64` for a photo. PDFs and photo-derived PDFs are stored privately. |
| `POST /documents/{id}/prepare` | Extracts, embeds, and finds topics for an owned source. The workspace calls it after upload. A failed or interrupted source can be prepared again. Scanned pages park the source in `needs_review` until the learner confirms or skips each page. |
| `GET /documents/{id}/review`, `GET /documents/{id}/review/{page}/image` | Lists per-page drafts with uncertain spans, and renders one owned page image for review. |
| `POST /documents/{id}/review/{page}/confirm`, `/skip`, `/retry` | Confirms edited text, skips a page, or retries recognition for one owned page. |
| `GET /documents`, `GET /documents/{id}`, `DELETE /documents/{id}` | Lists, reads and deletes owned sources. PDF deletion removes the private object before cascading the database rows. |
| `GET /documents/{id}/topics`, `GET /mastery`, `GET /reviews` | Returns learner-owned rows. Mastery ranks weak topics first and reports source and topic titles, graded and low-score counts, and the weakness flag (`document_id` optional). `GET /reviews` returns persisted spaced-repetition rows ordered by `due_at.asc,topic_id.asc`, with optional `due_only` and `document_id` filters plus `stage`, `interval_days`, and `is_due`. |
| `GET /documents/{id}/pdf`, `GET /documents/{id}/chunks/{chunk_id}` | Opens the owned private PDF or exact extracted passage. |
| `POST /questions`, `POST /attempts`, `POST /ask` | Generates a verified question, stores a graded attempt, or returns a cited answer or source refusal. Service errors expose a safe message and stable code. |
| `POST /transcribe` | Transcribes one spoken answer on a ready owned source and returns editable text. Audio is never stored. |

PDFs are capped at 8 MiB decoded, text at 100,000 characters, and HTTP request bodies at the base64 size for 8 MiB plus 8 KiB for JSON overhead. Photos accept PNG, JPEG, and WebP up to 8 MiB and 8000 px per side, and are stored as a normalized one-page private PDF. Spoken answers upload mono 16-bit WAV at 16 or 24 kHz up to 120 seconds and 6 MiB; the browser records and converts locally. URL intake records HTTP(S) URLs without fetching them. Use OpenAPI at `/openapi.json` for the exact payloads.

Preparation calls the ingestion service in `apps/api/app/ingestion/`: text-based PDF pages via `pypdf` (physical page numbers), pasted notes (deterministic paragraph numbers), and public articles via Trafilatura behind an SSRF-safe fetcher (public destinations only, pinned connections, redirect/hop caps, 2 MiB streamed cap, paste fallback). Pages without a usable text layer render at bounded pixel size and transcribe through Spark multimodal with one image per request and at most 20 OCR pages per document; nothing is indexed until the learner confirms each page. Run the offline three-input check from the repo root.

```powershell
uv run --directory apps/api --locked python -m scripts.check_ingestion
```

It extracts generated PDF, notes, and article fixtures twice each, verifies the exact chunk rows the next phase will consume, and prints them as JSON.

## Retrieval and topics

The API windows ingestion units with the pinned E5 tokenizer (500 tokens, 50 overlap, pages never joined), embeds them with multilingual E5 Small ONNX, retrieves with scoped lexical plus pgvector cosine search fused by RRF, and extracts Spark topics with verbatim evidence. Provision the weights once (470 MB download, git-ignored; x86-64 with AVX2):

```powershell
uv run --directory apps/api python -m scripts.provision_e5_onnx
```

Weights land in `apps/api/.onnx/e5-small` (override with `E5_ONNX_DIR`). Source: `intfloat/multilingual-e5-small` at revision `614241f622f53c4eeff9890bdc4f31cfecc418b3`; the loader verifies sizes and SHA-256 digests. Run the gates from the repo root:

```powershell
uv run --directory apps/api python -m scripts.check_chunking
uv run --directory apps/api python -m scripts.check_e5_onnx
uv run --directory apps/api python -m scripts.check_retrieval
uv run --directory apps/api python -m scripts.check_retrieval_isolation
uv run --directory apps/api python -m scripts.check_topics
uv run --directory apps/api python -m scripts.check_questions
uv run --directory apps/api python -m scripts.check_grading
uv run --directory apps/api python -m scripts.check_qa
uv run --directory apps/api python -m scripts.check_scans
uv run --directory apps/api python -m scripts.check_voice
uv run --directory apps/api python -m scripts.check_adaptive
uv run --directory apps/api python -m scripts.check_reviews
uv run --directory apps/api python -m scripts.check_eval --phase all
```

`check_scans` verifies scan and photo fixtures offline, the review/confirm/retry flow with isolation and deletion on the test database, and live Spark multimodal transcription of a scan and a photo. `check_voice` verifies WAV validation, error mapping, and the DTO boundary offline, ownership and zero persistence on the test database, and live transcription of locally synthesized speech. `check_adaptive` verifies server-selected difficulty, transition boundaries, repeat-question suppression, concurrent attempt serialization, duplicate question avoidance, cross-user/cross-document isolation, and live generation across `easy`, `medium`, and `hard`. `check_reviews` verifies clock-controlled 1/3/7-day scheduling and `< 60` reset, exact `0`/`59`/`60`/`null` boundaries, ordinary practice preservation, historical backfill idempotency, replay/concurrent attempt safety, and two-user/two-document isolation plus deletion cleanup.

`check_questions` verifies the question service on disposable fixtures (cross-owner denial, clean abstention, atomic rubric store, rubric privacy over REST) and, with `META_API_KEY`, generates all four kinds live in English and Hindi. `check_grading` verifies scoring, null-score persistence, stale-evidence failure, cross-user denial, and attempt privacy, then grades five hand-labeled answers plus injection-only and Hindi answers live. `check_qa` verifies active-document scoping and refusal projection, then matches supported EN/HI answers and unrelated, similar, and instruction-only refusals live. `check_eval` runs the fixed v1 grounding evaluation (`--phase 0|1|2|3|all`, `--finalize` with a manual support review) against the frozen labeled set and unseen 12-page PDF in `apps/api/eval/v1/`; per-case records and `J1`–`J5` metrics land in git-ignored `eval/v1/results/`.

Provision the E5 artifacts for `check_chunking`, `check_e5_onnx`, `check_retrieval`, and the live phase of `check_qa`. `check_topics` needs `META_API_KEY` and uses an in-memory fixture. The hosted gates use a migrated test project and create disposable fixtures. See [Testing](TESTING.md#model-and-hosted-gates) for each gate's dependencies, including which phases need Spark.

Run the hosted isolation gate from the repo root with the test project's API settings and Session pooler `DATABASE_URL` in `.env`.

```powershell
uv run --directory apps/api --locked python -m scripts.check_isolation
```

The check creates two temporary anonymous learners with synthetic content, calls FastAPI and Supabase as each learner, and removes the fixtures and identities.

The hosted check passed on December 11, 2026. Each learner could read their own rows and PDF. The other learner could not read or delete them, and unauthenticated requests could not download the PDF. The migration applied to a clean hosted project and the second CLI dry run found zero pending migrations. Local Docker reset remains unverified.

## Live smoke checks

Set `META_API_KEY` and `DATABASE_URL` in the ignored root `.env`. Use an API key from [Meta Model API](https://dev.meta.ai/platform). In Supabase, open **Connect** and choose **Session pooler** for IPv4 compatibility. Copy that PostgreSQL URI to `DATABASE_URL`, replace the password placeholder and percent-encode special characters in the password.

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
uv run --directory apps/api python -m app.smoke spark
uv run --directory apps/api python -m app.smoke db
```

The Spark command makes one authenticated request to `POST https://api.meta.ai/v1/chat/completions` using `muse-spark-1.3` by default. It requests structured output, parses the assistant content in `choices[0].message.content`, checks that the response finished normally, and validates the JSON against a local schema. The DB command makes a PostgreSQL connection over TLS and runs `SELECT 1`. Both commands report failures without printing keys or connection strings. [Meta structured output](https://dev.meta.ai/docs/structured-output) · [Supabase connection options](https://supabase.com/docs/guides/database/connecting-to-postgres)

## Hosting setup

- **Supabase** hosts PostgreSQL, anonymous auth, private study material, and the versioned RLS schema.
- **Vercel** serves the [public frontend](https://project-3treb.vercel.app). It uses Next.js, project root `apps/web`, the monorepo npm lockfile, and response security headers configured in [next.config.ts](apps/web/next.config.ts). Store `NEXT_PUBLIC_API_URL` as a production **Config** variable and redeploy when it changes.
- **Render** serves the [API](https://groundtutor-ai-api.onrender.com) from Docker root `apps/api`, with health check `/health`. The image installs production dependencies only (`uv sync --locked --no-dev`), provisions the pinned 118 MB quantized multilingual E5 Small model and the intfloat tokenizer at build time, and automatically enables `TRUST_PROXY_HEADERS` when `RENDER` is set. Backend credentials belong in the Render environment. Set `CORS_ORIGINS` to the Vercel production origin.
- Apply all versioned migrations, including `20261212100000_attempt_mastery.sql`, `20261212110000_ocr_review.sql`, `20261212130000_adaptive_difficulty.sql`, and `20261212150000_spaced_repetition.sql`, before deploying either app. After both deploys, open the public web URL in incognito and repeat the grading, mastery, citation, and deletion flow using disposable study material.

## First-hour verification

- The Next.js production build, web and API lint, TypeScript checking and three API tests passed locally. The production web homepage and the running Uvicorn `/health` route both returned HTTP 200.
- On December 11, 2026, the local Spark smoke command called `muse-spark-1.3` over the authenticated Meta API, received HTTP 200 and validated the JSON response against its schema.
- The local DB smoke command connected to the project's Supabase Session pooler over TLS and received `1` from PostgreSQL `SELECT 1`.
- Vercel was provisioned with the Next.js preset and the `apps/web` root. A Render project is ready for the API. Docker and hosted deployment need their own verification.

## AI assistance

Codex built the scaffolding, workspace, and integration routes. Muse Code built the ingestion, retrieval, and model services. GroundTutor uses Meta Muse Spark to find topics, generate and verify questions, grade answers, and answer questions from the learner's source.
