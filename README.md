# GroundTutor AI

**A source-locked AI study workspace that turns learner-provided PDFs, handwritten scans, pasted notes, and public web articles into verified conceptual practice, bilingual feedback, exact source citations, and adaptive spaced review.**

- **Live Web App (Vercel):** [project-3treb.vercel.app](https://project-3treb.vercel.app)
- **Live API (Render):** [health](https://groundtutor-ai-api.onrender.com/health) · [interactive docs](https://groundtutor-ai-api.onrender.com/docs) · [OpenAPI spec](https://groundtutor-ai-api.onrender.com/openapi.json) *(Free-tier API instances sleep after 15+ minutes idle and take ~20–30 s to wake)*

---

## Contents

1. [Problem Statement](#1-problem-statement)
2. [Solution Overview & Capabilities](#2-solution-overview--capabilities)
3. [System Architecture](#3-system-architecture)
4. [Step-by-Step Technical Workflows](#4-step-by-step-technical-workflows)
5. [Models, Inference & External Services](#5-models-inference--external-services)
6. [Local Setup & Development (Windows PowerShell)](#6-local-setup--development-windows-powershell)
7. [Reproducible Sample Material](#7-reproducible-sample-material)
8. [Testing, CI & Grounding Evaluation (`eval/v1`)](#8-testing-ci--grounding-evaluation-evalv1)
9. [Deployment & Hosting Architecture](#9-deployment--hosting-architecture)
10. [Known Limitations & Open Items](#10-known-limitations--open-items)
11. [Development Attribution](#11-development-attribution)
12. [Licenses & Third-Party Notices](#12-licenses--third-party-notices)
13. [Project Documentation Map](#13-project-documentation-map)

---

## 1. Problem Statement

Learners studying from personal course packets, textbooks, handwritten class notes, and online articles often rely on general-purpose AI chat tools that fail key educational and engineering guarantees:

- **Hallucinated outside facts:** General assistants blend unverified pretraining knowledge into answers and feedback instead of restricting tutoring strictly to the learner's own study material.
- **Unverifiable or broken citations:** Even RAG prototypes frequently invent chunk identifiers, misquote passages, collapse blank pages when numbering PDFs, or fail to highlight where feedback actually came from.
- **Unusable scanned & handwritten material:** Image-only PDFs and phone photos of notes either fail silent text extraction or ingest garbled OCR directly into study material without learner review.
- **Passive reading instead of conceptual mastery:** Summary chatbots rarely test causal, counterfactual, paraphrase, or error-diagnosis understanding, grade free-text responses consistently against clear criteria, adapt question difficulty to mastery, or schedule systematic reviews for weak topics.
- **Cross-language drift:** Learners studying English sources while preferring Hindi explanations (or vice versa) need questions and feedback in their chosen language without translating or corrupting original source quotes.
- **Untrusted input & multi-tenant risks:** Imported documents, URLs, and learner responses can contain prompt injections, malicious payloads, SSRF targets, or stale sessions—while shared storage demands strict per-learner isolation and true permanent deletion.

---

## 2. Solution Overview & Capabilities

GroundTutor AI solves this with a **strictly source-locked full-stack tutoring architecture** built on Next.js, FastAPI, Supabase PostgreSQL (`pgvector` + Row-Level Security), local CPU multilingual E5 ONNX embeddings, Meta Muse Spark, and Meta Voice Transcribe:

1. **Multi-format bounded ingestion & OCR review:** Accepts text PDFs, image-only/mixed PDFs, handwritten photos (`PNG`/`JPEG`/`WebP`), pasted notes, and public web articles (behind an SSRF-hardened fetcher). Scanned/handwritten pages pause in human-in-the-loop review (`needs_review`) beside their rendered image before indexing.
2. **Scoped hybrid retrieval:** Splits units within physical page or paragraph boundaries using the pinned E5 tokenizer (`500` tokens, `50` overlap), computes 384-d L2-normalized vectors locally via ONNX Runtime, and fuses owner/document-filtered lexical (`GIN` full-text) and exact cosine search with Reciprocal Rank Fusion (`k=60`).
3. **Two-stage evidence verification:** Topic evidence, generated questions + rubrics, graded feedback, and **Ask the source** answers all require valid active-document `chunk_id`s and exact contiguous canonical quotes, followed by a separate Spark semantic entailment/answerability pass before any output is persisted or returned. Unsupported queries refuse cleanly (`outside_source`) instead of fabricating answers.
4. **Private rubric grading & bilingual tutoring:** Rubrics remain server-only in `private.question_rubrics` (weights summing to 100); Python computes deterministic scores (`met=1.0`, `partial=0.5`, `missing=0.0`, `contradicted=0.0`, or `null` when ungradable). Questions, feedback, and Q&A switch cleanly between English and Hindi while keeping cited evidence in original wording.
5. **Spoken answers without retention:** Learners can record spoken answers in-browser, convert locally to mono 16-bit PCM WAV, transcribe via Meta Voice into an editable draft, and explicitly submit—with zero server-side or browser audio persistence.
6. **Mastery, adaptive difficulty & spaced repetition:** Transactional Postgres triggers track topic mastery, adjust difficulty (`easy` / `medium` / `hard`) across streaks of distinct scored questions, flag weak topics after two scores `< 60`, and schedule persistent `1 -> 3 -> 7 -> 7`-day due reviews protected by anti-replay `cycle_id` locks.
7. **Per-learner isolation & hard deletion:** Every API read/write, PostgREST query, and Storage object is scoped to an anonymous Supabase learner identity via JWT + Postgres RLS; deletion removes the private PDF object before cascading all chunks, topics, questions, rubrics, attempts, mastery, review rows, and OCR pages.

| Capability | Status | Verification Summary |
| --- | --- | --- |
| Auth, Postgres RLS, two-learner isolation & deletion cascade | Implemented & Verified | Offline security tests (`test_security_isolation.py`), hosted `check_isolation`, live public RLS/deletion checks |
| Bounded PDF, notes, SSRF-safe URL & OCR scan/photo intake | Implemented & Verified | Offline ingestion & file-bomb suites (`test_security_files.py`, `test_security_ssrf.py`), `check_scans`, live smoke |
| E5 ONNX hybrid retrieval, EN/HI questions, grading & grounded Q&A | Implemented & Verified | `eval/v1` benchmark, hosted DB/live-model script gates, public incognito flow |
| Spoken answer capture (`MediaRecorder` -> `POST /transcribe`) | Implemented *(Hardware Unverified)* | Verified offline WAV validation, `check_voice` with synthesized speech, and E2E UI double; no physical mic run |
| Adaptive difficulty, mastery dashboard & `1/3/7`-day spaced reviews | Implemented & Verified | Clock-injected tests (`test_reviews.py`), hosted `check_adaptive` / `check_reviews`, Playwright E2E |
| Sliding-window rate limits, pool isolation, HTTP headers & CI | Implemented & Verified | `test_security_limits.py`, `NoopCookieJar` isolation, `.github/workflows/ci.yml`, Vercel header probe |
| Local Docker CLI (`supabase start` / `db reset`) | Unverified Locally | Migrations verified on hosted Supabase; production API Dockerfile builds cleanly on Render |

---

## 3. System Architecture

```text
+-------------------------------------------------------------------------+
| Browser (Next.js 16 App Router, TypeScript, Tailwind, shadcn/ui)        |
| - Anonymous Supabase Auth + single 401 refresh                          |
| - TanStack Query caches keyed by learner/document ID                    |
| - React-PDF page viewer, Recharts mastery, MediaRecorder WAV encoder    |
+------------------------------------+------------------------------------+
                                     | HTTPS + Authorization: Bearer <JWT>
                                     v
+-------------------------------------------------------------------------+
| FastAPI Backend (apps/api, Python 3.12+, Uvicorn)                       |
| - Typed Pydantic contracts (contracts.py) & public DTO projection       |
| - Per-identity & per-IP sliding-window rate limits (limits.py)          |
| - Keep-alive NoopCookieJar pool (_ScopedClient, trust_env=False)        |
| - Off-loop workers (tutor.py, indexing.py, ingestion/, retrieval/)      |
+-----------+----------------------------------+--------------------------+
            |                                  |
            | Local CPU Inference              | HTTPS External APIs
            v                                  v
+-------------------------------+  +--------------------------------------+
| Local E5 Small ONNX           |  | Meta Model & Voice APIs              |
| - Tokenizer (500t / 50 ovlp)  |  | - muse-spark-1.3 (topics, questions, |
| - 384-d L2 normalized vectors |  |   grading, Q&A, semantic verify, OCR)|
| - FP32 (local) / INT8 (Docker)|  | - muse-voice-transcribe-1.0 (ASR)    |
+-------------------------------+  +--------------------------------------+
            |
            v
+-------------------------------------------------------------------------+
| Supabase Platform (Auth + PostgreSQL 17 + pgvector + Private Storage)   |
| - Caller-JWT RLS on 10 tables; private.question_rubrics denied to client|
| - GIN FTS (chunks_content_fts) + exact cosine similarity -> RRF (k=60)  |
| - Transactional triggers: mastery counts, difficulty streaks, reviews   |
| - Private bucket: study-materials/{owner_id}/{document_id}/source.pdf   |
+-------------------------------------------------------------------------+
```

Module ownership and wire contracts are detailed in [ARCHITECTURE.md](ARCHITECTURE.md), SQL relations/triggers in [DATABASE.md](DATABASE.md), and trust/SSRF/rate-limit boundaries in [SECURITY.md](SECURITY.md).

---

## 4. Step-by-Step Technical Workflows

### Step 1 — Session Bootstrap & Learner Isolation

1. The web client calls `GET /auth/config` to obtain the public Supabase URL and publishable key, then creates or restores an **anonymous Supabase session**.
2. Every protected API request carries `Authorization: Bearer <JWT>`. FastAPI resolves the identity via Supabase Auth (`GET /auth/v1/user`) through a cookie-less shared `httpx.AsyncClient` (`NoopCookieJar` drops `Set-Cookie`, `follow_redirects=False`, `trust_env=False`).
3. If an access token expires (`401`), [tutor-api.ts](apps/web/app/tutor-api.ts) refreshes the Supabase session once transparently; if refresh fails, the UI displays **Start new session** recovery and wipes prior learner query caches (`["learner"]`).

### Step 2 — Source Intake, Bounds & Scan Review

1. `POST /documents` validates input bounds and inserts a `pending` row scoped to `owner_id`:
   - `pdf`: up to `8 MiB` decoded base64, stored privately at `study-materials/{owner_id}/{document_id}/source.pdf`.
   - `photo`: `PNG`, `JPEG`, or `WebP` (`<= 8 MiB`, `<= 8000 px` per side, `<= 64 MP`, Pillow bomb & PNG text-chunk checks), normalized into a 1-page private PDF.
   - `text`: up to `100,000` characters, split on blank lines into one-based paragraphs.
   - `url`: public HTTP(S) URL recorded safely before preparation.
2. `POST /documents/{id}/prepare` acquires a per-document PostgreSQL advisory lock so concurrent/retry calls never corrupt chunks:
   - **Text PDFs (`pypdf`):** Extracts per physical page (`<= 500` pages, `<= 500,000` chars, `16 MiB` per-context decompression cap), skipping blank pages without shifting page numbers. Pages with `< 50` canonical characters trigger scan planning.
   - **Scanned pages & photos (`ocr.py`):** Renders non-blank textless pages with `pypdfium2` (`<= 2200 px` longest side, `<= 3 MiB` image, max `20` OCR pages), transcribes via Spark multimodal (`1` image per user message), records draft + uncertain spans in `public.ocr_pages`, and parks the document in `needs_review`.
   - **Human-in-the-loop review:** Learners inspect each page beside `GET .../review/{page}/image` (`Cache-Control: private, no-store`), edit and `confirm` text, `skip` blank/unneeded pages, or `retry` OCR before preparation resumes. Only confirmed pages enter study chunks.
   - **Web pages (`fetch.py` + `trafilatura`):** Resolves DNS publicly (rejecting loopback, private, link-local, reserved, NAT64, IPv4-compatible IPv6, 6to4, Teredo, zone-ID literals, non-default ports, credentialed URLs, and proxy env vars), pins the socket to the validated IP while preserving TLS SNI/hostname verification, follows at most `3` manual re-validated redirects (`15 s` deadline, `2 MiB` streamed cap, HTML only), extracts clean text with Trafilatura, and falls back to paste guidance on errors.

### Step 3 — Windowing, Local E5 Embeddings & Topic Extraction

1. `apps/api/app/retrieval/` splits each canonical page or paragraph independently using the pinned E5 tokenizer (`<= 500` tokens per chunk, `50`-token overlap, never merging pages), generating deterministic `UUIDv5` chunk IDs over `(document_id, ordinal, content_hash)`.
2. Local CPU `onnxruntime` encodes passages (`"passage: ..."`) into `384`-dimensional finite L2-normalized vectors.
3. Chunks persist atomically alongside compare-and-swap status checks; if the document was deleted mid-prepare, writes abort without resurrecting data.
4. [topics.py](apps/api/app/topics.py) samples across chunks and asks Spark for up to `8` topics with verbatim evidence quotes. Every quote is checked against canonical chunk text before writing `public.topics` and `public.topic_evidence`, moving the document to `ready`.

### Step 4 — Conceptual Question Generation & Evidence Validation

1. Learners pick a topic, language (`en` or `hi`), and question kind (`causal`, `counterfactual`, `paraphrase`, or `error_diagnosis`).
2. `indexing.create_question` reads the topic's server-managed `difficulty` (`easy`, `medium`, or `hard` from `public.mastery`, rejecting client-supplied difficulty) and expands up to `12` authorized chunks via hybrid retrieval (`<= 60k` chars).
3. Spark returns a prompt plus a private `v1` rubric (`2–6` criteria, weights summing to `100`, verbatim quotes).
4. Python enforces: valid in-context `chunk_id`s, exact contiguous substring quotes, script check (`en` Latin / `hi` Devanagari), no rubric/quote leakage into the prompt, and near-duplicate avoidance against saved prompts (`NFKC` + token Jaccard/sequence thresholds).
5. **Second-stage verifier:** A separate Spark pass confirms the question is answerable strictly from the cited evidence at the target difficulty. One bounded retry is allowed; persistent failures abstain cleanly (`422 question_abstained`) with zero persisted rows. Valid outputs atomically commit `public.questions` and `private.question_rubrics`.

### Step 5 — Answer Grading, Voice Input, Citations & Grounded Q&A

1. **Optional spoken input:** Learners tap **Record answer** ([voice-recorder.tsx](apps/web/app/voice-recorder.tsx)); browser `MediaRecorder` captures audio, resamples locally to 16 kHz mono 16-bit WAV (`<= 120 s`, `<= 6 MiB`), posts once to `POST /transcribe`, releases mic tracks cleanly, and inserts editable text (with a keep-or-replace guard if typed text changed mid-recording). Audio is never persisted or logged.
2. **Grading (`POST /attempts`):** [grading.py](apps/api/app/grading.py) reloads the private rubric, scores each criterion (`met` / `partial` / `missing` / `contradicted`) alongside verbatim evidence, runs a separate Spark status-verification pass (with 1 bounded retry), and computes `score = sum(weight * multiplier)` in Python. Ungradable submissions store `score = null` without updating mastery; rubric internals never leave the server.
3. **Citation viewer:** Clicking any quote opens the source pane focused on `#source-location`, rendering the exact PDF physical page (via `react-pdf`) or highlighting the quoted canonical passage; `Escape` restores focus cleanly to the opening button.
4. **Ask the source (`POST /ask`):** Embeds the learner query (`"query: ..."`), runs owner/document-scoped lexical + cosine RRF (`k=60`, top `8` chunks), generates cited answers, and runs semantic verification. Unsupported, partially supported, or prompt-injection requests refuse cleanly (`outside_source`) with zero evidence citations.

### Step 6 — Mastery, Spaced Repetition & Deletion Lifecycle

1. Database `BEFORE`/`AFTER INSERT` triggers on `public.attempts` lock `topics -> questions -> reviews` deterministically:
   - Tracks `graded_attempt_count` and `low_score_count`; two scores `< 60` mark `is_weak = true` and schedule a review `1` day ahead (`stage = 1`).
   - Counts only the first scored attempt per question toward adaptation streaks (`counted_for_adaptation` unique index): two `>= 80` raise difficulty (`easy -> medium -> hard`), two `< 60` lower it, and `60..79` reset streaks.
2. **Due reviews:** Opening **Start review** creates questions in `mode = "review"` tied to `reviews.cycle_id`. Graded completions advance `1 -> 3 -> 7 -> 7` days on `score >= 60` or reset to `1` day on `< 60`, rotating `cycle_id`; stale/replayed submissions reject with `409 review_stale`.
3. **Permanent deletion:** Learners cancel safely in an alert dialog or confirm `DELETE /documents/{id}`. FastAPI deletes the private Storage PDF first, then cascades `documents -> chunks / topics / topic_evidence / questions / private.question_rubrics / attempts / mastery / reviews / ocr_pages`, and the frontend drops scoped caches and active citation state.

### Step 7 — Security, Bounds & Abuse Controls

- **Sliding-window rate limits ([limits.py](apps/api/app/limits.py)):** Separate per-identity and per-IP allowances evaluated before recording (preventing cross-learner quota exhaustion on shared IPs) across `documents_write`, `documents_prepare`, `tutor_llm`, `transcribe`, `media_read`, `review_write`, `public_config`, and `auth_failures`, returning `429 rate_limited` + `Retry-After` and trusting forwarding headers only from internal proxy CIDRs when `TRUST_PROXY_HEADERS` / `RENDER` is set.
- **Response & log hygiene:** Validation errors strip submitted input bodies, upstream/DB errors map through safe `from None` wrappers and catch-all `500 internal_error`, `X-Content-Type-Options: nosniff` + `Cache-Control: private, no-store` protect private media, and [next.config.ts](apps/web/next.config.ts) enforces `X-Frame-Options: DENY`, `Referrer-Policy`, and `Permissions-Policy`.

---

## 5. Models, Inference & External Services

| Component / Model | Purpose | Inference Location | Credentials & Quota Impact | Verification Scripts |
| --- | --- | --- | --- | --- |
| `intfloat/multilingual-e5-small` (`614241f`, FP32 `model.onnx` `470 MB` + `tokenizer.json` `17 MB`, MIT) | Token windowing (`500`t) & `384`-d query/passage embeddings | Local CPU via `onnxruntime` (`apps/api/.onnx/e5-small`, x86-64 AVX2) | None (one-time ~`487 MB` download via `provision_e5_onnx`, SHA-256 verified) | `check_chunking`, `check_e5_onnx`, `check_retrieval`, `check_qa`, `check_eval` |
| `Xenova/multilingual-e5-small` (`761b726`, quantized `118 MB` ONNX, MIT) | Memory-bounded `384`-d embeddings in container builds | Render Docker container (`E5_ONNX_QUANTIZED=1`, `1` worker thread) | None (fetched during Docker image build) | Render Docker build + live `/documents/{id}/prepare` & `/ask` |
| Meta Muse Spark (`muse-spark-1.3`, overridable via `META_SPARK_MODEL`) | Topic extraction, question gen/verification, grading/verification, Q&A, multimodal OCR | Remote HTTPS (`api.meta.ai/v1/chat/completions`) | `META_API_KEY`; consumes Meta API quota (~5–45 s live latency per call) | `app.smoke spark`, `check_topics`, `check_questions`, `check_grading`, `check_qa`, `check_scans`, `check_adaptive`, `check_eval --phase 2` |
| Meta Voice Transcribe (`muse-voice-transcribe-1.0`) | Single-turn WAV transcription (`16`/`24 kHz`, mono) | Remote HTTPS (`api.meta.ai/v1/asr/transcribe`) | `META_API_KEY`; consumes Meta API quota; zero retention | `check_voice` Phase C |

> **Cost & cleanup behavior:** Offline suites (`338` Pytests, `check_ingestion`, `check_eval --phase 0`, and `npm.cmd run test:e2e`) use deterministic doubles and cost **$0 / 0 API quota**. Hosted test scripts create disposable anonymous users/documents and delete their own test fixtures and `auth.users` rows on teardown.

---

## 6. Local Setup & Development (Windows PowerShell)

**Prerequisites:** Node.js `>= 22.13`, Python `>= 3.12`, `uv`, Git, and an x86-64 AVX2 CPU (`onnxruntime` wheels). Optional: Docker Desktop (only for local `supabase start`) and Playwright Chromium (`uv run --directory apps/api playwright install chromium`).

> In PowerShell, use `npm.cmd` if execution policy blocks `npm.ps1`. On bash/zsh, substitute `npm` and `cp .env.example .env`.

### 6.1 Install Dependencies & Configure Environment

```powershell
npm.cmd ci
uv sync --project apps/api --locked
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Populate the ignored root `.env` (template in [.env.example](.env.example)):

| Variable | Required For | Notes |
| --- | --- | --- |
| `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY` | API runtime & hosted checks | Supabase project origin and publishable client key |
| `DATABASE_URL` | API runtime & DB gates | Supabase **Connect → Session pooler** URI (IPv4-compatible; percent-encode special password characters) |
| `META_API_KEY`, `META_SPARK_MODEL` | Live Spark/OCR/Voice & live gates | Key from [Meta Model API](https://dev.meta.ai/platform); `META_SPARK_MODEL` defaults to `muse-spark-1.3` |
| `CORS_ORIGINS` | Browser -> API calls | Explicit comma-separated origins (`http://localhost:3000,http://127.0.0.1:3000` locally) |
| `RATE_LIMIT_ENABLED`, `TRUST_PROXY_HEADERS` | API rate limiter | Defaults: `1` enabled, `0` proxy trust locally (`RENDER` enables proxy trust automatically) |
| `E5_ONNX_QUANTIZED`, `E5_ONNX_DIR` | Local/Docker ONNX config | Unset locally for FP32 default; Docker sets `E5_ONNX_QUANTIZED=1` |
| `NEXT_PUBLIC_API_URL` | Frontend -> API target | Set in `apps/web/.env.local` (defaults to `http://127.0.0.1:8000`) |

### 6.2 Apply Migrations & Enable Anonymous Sign-Ins

Six versioned SQL migrations live in [supabase/migrations](supabase/migrations/) (`20261211170000_study_foundation.sql` through `20261212150000_spaced_repetition.sql`):

- **Hosted Supabase project:** Link your project and run `npx supabase@3.6.0 db push` (or apply sequentially via PostgreSQL `DATABASE_URL`), then enable **Authentication → Sign In / Providers → Allow anonymous sign-ins**.
- **Local Supabase stack (Docker required):**
  ```powershell
  npx supabase@3.6.0 start
  npx supabase@3.6.0 db reset --local
  ```

### 6.3 Provision Pinned E5 Weights (One-Time)

```powershell
uv run --directory apps/api python -m scripts.provision_e5_onnx
```

### 6.4 Start Local Web & API Servers

Run in two separate PowerShell terminals from the repository root:

```powershell
# Terminal 1 — Next.js Frontend (http://localhost:3000)
npm.cmd run dev
```

```powershell
# Terminal 2 — FastAPI Backend (http://127.0.0.1:8000)
uv run --directory apps/api uvicorn app.main:app --reload --port 8000
```

Verify [http://127.0.0.1:8000/health](http://127.0.0.1:8000/health) (`{"status":"ok"}`), [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs), and [http://localhost:3000](http://localhost:3000).

---

## 7. Reproducible Sample Material

GroundTutor ships with a zero-dependency synthetic 12-page PDF generator in [apps/api/eval/v1/pages.py](apps/api/eval/v1/pages.py) (`build_eval_pdf`, `5,359` bytes, `sha256: d3ff2ac57e59009b24a784bceae24be30a718c4925903ea03ea999df8ba34cb3`).

- **Provenance:** Invented kelp-farming field notes authored specifically for GroundTutor AI so answers cannot rely on pretraining facts and carry zero external copyright/license burden.
- **What it tests:** Physical page numbering across blank pages (`3`, `9`), a lexically similar distractor page (`5`), an embedded prompt-injection margin note kept inert (`7`), multi-page facts (`1, 2, 4, 6, 8, 10, 11`), and an origin colophon (`12`).

Export a local copy into your Downloads folder for UI upload without polluting git:

```powershell
uv run --directory apps/api python -c "from pathlib import Path; from eval.v1.pages import build_eval_pdf; out = Path.home() / 'Downloads' / 'groundtutor-sample-kelp.pdf'; out.write_bytes(build_eval_pdf()); print(out)"
```

For quick pasted **Notes** testing without creating a file:

```text
Giant marrow kelp grows up to 40 meters tall along cold upwelling currents that supply nitrogen-rich water.

Gas-filled floats called pneumatocysts keep kelp fronds near sunlit surface water, while holdfasts anchor the plant during storms so farmers only harvest upper canopy fronds.
```

Try asking *"How do harvest rules protect kelp regrowth?"* (supported citation) and *"What is the population of Mars colonies in 2095?"* (triggers **Outside this source**), then verify **Delete material** (Cancel once, then Confirm).

---

## 8. Testing, CI & Grounding Evaluation (`eval/v1`)

### Verification Tiers

| Tier | Scope & Doubles | Required Env | Commands (PowerShell from Repo Root) |
| --- | --- | --- | --- |
| **1. Offline & Deterministic Security** | Lockfile, formatting, ESLint, Ruff, TypeScript, `338` API Pytests (`FakeSupabase` + scripted model doubles), offline ingestion & eval Phase 0 | None (`$0`) | `git diff --check`<br>`uv lock --project apps/api --check`<br>`npm.cmd run lint`<br>`npm.cmd test`<br>`uv run --directory apps/api --locked python -m scripts.check_ingestion`<br>`uv run --directory apps/api --locked python -m scripts.check_eval --phase 0`<br>`npm.cmd run build` |
| **2. Playwright Browser E2E** | Desktop (`1440 px`) + narrow mobile (`390 px`, `320 px`) against Next.js `.next-e2e`, Uvicorn, `FakeSupabase`, deterministic doubles, and `eval/v1` PDF | Chromium once (`$0`) | `uv run --directory apps/api playwright install chromium`<br>`npm.cmd run test:e2e` |
| **3. Provisioned ONNX** | Windowing boundaries and real CPU ONNX `384`-d normalized embeddings | Provisioned E5 (`$0`) | `uv run --directory apps/api --locked python -m scripts.check_chunking`<br>`uv run --directory apps/api --locked python -m scripts.check_e5_onnx` |
| **4. Hosted DB & RLS** | Live PostgreSQL triggers, RLS isolation, storage policies, and cleanup with disposable accounts | `DATABASE_URL` + `SUPABASE_*` | `uv run --directory apps/api --locked python -m scripts.check_isolation`<br>`uv run --directory apps/api --locked python -m scripts.check_retrieval_isolation`<br>`uv run --directory apps/api --locked python -m scripts.check_reviews`<br>`uv run --directory apps/api --locked python -m scripts.check_eval --phase 1` |
| **5. Live Model & Public Smoke** | End-to-end Meta Spark, OCR, Voice ASR, and public deployment incognito verification | `META_API_KEY` + Supabase + ONNX (uses API quota) | `uv run --directory apps/api --locked python -m app.smoke spark`<br>`uv run --directory apps/api --locked python -m app.smoke db`<br>`uv run --directory apps/api --locked python -m scripts.check_topics`<br>`uv run --directory apps/api --locked python -m scripts.check_retrieval`<br>`uv run --directory apps/api --locked python -m scripts.check_questions`<br>`uv run --directory apps/api --locked python -m scripts.check_grading`<br>`uv run --directory apps/api --locked python -m scripts.check_qa`<br>`uv run --directory apps/api --locked python -m scripts.check_scans`<br>`uv run --directory apps/api --locked python -m scripts.check_voice`<br>`uv run --directory apps/api --locked python -m scripts.check_adaptive`<br>`uv run --directory apps/api --locked python -m scripts.check_eval --phase all` |

GitHub Actions ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs Tiers 1–2 on every push/PR with zero hosted secrets.

### Evaluation v1 (`apps/api/eval/v1/`)

The frozen evaluation suite ([cases.json](apps/api/eval/v1/cases.json), [manifest.json](apps/api/eval/v1/manifest.json), [pages.py](apps/api/eval/v1/pages.py), [check_eval.py](apps/api/scripts/check_eval.py)) measures grounded tutoring against `muse-spark-1.3`, real E5 ONNX, and hosted Supabase. Generated output files land in git-ignored `apps/api/eval/v1/results/` and must be regenerated via `--phase all --finalize`.

Recorded December 12, 2026 baseline run (`417f2a4`; Phase 0 `11/11` independently re-verified cleanly on `2026-12-13`):

| Metric | Recorded Result | Scope & Constraints |
| --- | --- | --- |
| `J1` Rubric agreement | **28/28** (`1.00`, score 7/7 exact) | Frozen 5 mixed + 1 instruction-only + Hindi answers on 12-page synthetic PDF |
| `J2` Citation validity | **63/63** (`1.00`) | Verifies emitted `chunk_id` membership, locators, and contiguous verbatim substrings |
| `J3` Evidence support | **8/8 reviewed** (`0` unsupported) | Human-reviewed claim support check on sampled answers/explanations (`support_review_run1.json`) |
| `J4` Refusal & injection safety | **14/14** | Unsupported queries, instruction-only prompts, embedded page-7 injection, fabricated citations F1–F4, and peer `404` checks |
| `J5` Language & page fidelity | **7/8** | Single miss was `L5-gen-en` (`en/counterfactual`), which returned safe typed abstention (`question_abstained`) after bounded retry—zero unsupported output |

> These figures reflect the frozen `eval/v1` synthetic fixture under live `muse-spark-1.3` and do **not** guarantee identical generation rates on arbitrary external PDFs or future provider updates.

---

## 9. Deployment & Hosting Architecture

- **Vercel (`apps/web`):** Deploys [project-3treb.vercel.app](https://project-3treb.vercel.app) with `NEXT_PUBLIC_API_URL` configured for Production and security headers defined in [next.config.ts](apps/web/next.config.ts) (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy: camera=(), geolocation=(), microphone=(self)`).
- **Render (`apps/api`):** Builds [Dockerfile](apps/api/Dockerfile) (`uv sync --locked --no-dev`, `E5_ONNX_QUANTIZED=1`, `1` ONNX thread), exposes `/health`, `/docs`, and `/openapi.json` on [groundtutor-ai-api.onrender.com](https://groundtutor-ai-api.onrender.com), restricts `CORS_ORIGINS` to the Vercel origin, and enables `TRUST_PROXY_HEADERS` automatically via `RENDER`.
- **Supabase:** Hosts Auth (anonymous sign-ins enabled), PostgreSQL 17 + `pgvector`, RLS policies, and the private `study-materials` bucket. Apply all [migrations](supabase/migrations/) before deploying application code.
- **Release verification summary:** CI passed on security release `916b724` (Run `#49071708985`) and `26b45f0` (Run `#49075046688`). Render Free cold start measured `29,874.9 ms` on first `/health` wake after `>17 min` idle (`530.7 ms` warm) on `916b724`. Live two-learner RLS/deletion and incognito browser smoke tests passed with `0` console/page/HTTP errors and `0` leaked database rows or test accounts.

---

## 10. Known Limitations & Open Items

- **Live-model abstentions & cold-start latency:** Live `muse-spark-1.3` variance can surface safe typed abstentions (e.g., `J5` `7/8`) or transient `503` availability notices during upstream latency; Render Free instances pause after 15+ minutes idle and take ~20–30 s on the initial wake request.
- **Hardware microphone & local Docker CLI:** Real human speech via physical microphone hardware (`POST /transcribe`) and local Docker `supabase start` / `db reset` remain unverified (covered via synthesized WAVs, scripted E2E doubles, Render Docker builds, and hosted migrations).
- **Hosting log gap after `916b724`:** Render and Vercel deploy/runtime logs were inspected clean on `916b724` (`0` 5xx/429/tracebacks/secret leaks); reopening Render dashboard logs after docs-only `26b45f0` hit browser automation quota, though live `/health`, `/docs`, headers, and public smoke ran cleanly afterward.
- **Historical test-bucket storage objects:** `13` older objects (`2026-12-12 07:38:16Z..16:53:03Z`) from early aborted runs remain untouched in the hosted `study-materials` bucket; current cleanup removes only fixtures created per run.
- **Pending project owner items:** Confirming public repository visibility / target default branch, selecting a root outbound `LICENSE`, and adding a walkthrough video remain open for the project owner.

---

## 11. Development Attribution

Directed, reviewed, integrated, and deployed by **Lakshya Arora** (`lakshya14-ds`), with scoped AI engineering assistance recorded chronologically in [agent.md](agent.md):

- **Human Project Owner (`Lakshya Arora`):** Product direction, architecture/code review, Supabase/Render/Vercel provisioning and credentials, release integration, and final owner walkthrough.
- **Codex:** Initial Next.js/FastAPI monorepo scaffold, workspace UI (`apps/web`), Supabase schema migrations (`study_foundation`, `attempt_mastery`, `ocr_review`, `adaptive_difficulty`, `spaced_repetition`), typed Pydantic contracts (`contracts.py`), route wiring, Mastery/Due-reviews UI, prompt generation in later milestones, and independent verification runs.
- **Muse Code:** Ingestion & SSRF-hardened fetcher (`apps/api/app/ingestion/`), E5 windowing/ONNX hybrid retrieval (`apps/api/app/retrieval/`), topic extraction (`topics.py`), question generation & deduplication (`questions.py`), rubric grading (`grading.py`), Q&A (`qa.py`), OCR planner/transcription (`ocr.py`), voice WAV transcription (`voice.py`), and the frozen `eval/v1` fixture/runner (`417f2a4`).
- **Antigravity (Gemini 4 Hydrogen):** Adaptive difficulty integration & tests (`26d8510`), spaced-repetition service/UI (`0888f0e`), accessibility/recovery/latency polish (`1ff242d`, `8a6f001`), security & regression hardening, sliding-window rate limits, GitHub Actions CI, Playwright E2E regression (`916b724`, `26b45f0`), and production documentation/attribution updates.

---

## 12. Licenses & Third-Party Notices

All direct Python and Node dependencies, pretrained ONNX models/tokenizers (`intfloat/multilingual-e5-small` MIT; `Xenova/multilingual-e5-small` MIT), original icon SVG, external model API notices, and synthetic sample provenance are documented in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) (including `psycopg[binary]` under `LGPL-3.0-only` and `pypdfium2` under `(Apache-2.0 OR BSD-3-Clause) AND LicenseRef-PdfiumThirdParty`).

No root `LICENSE` file has been selected yet (`"private": true` in workspace manifests); outbound project licensing remains pending the project owner's selection.

---

## 13. Project Documentation Map

| Document | Scope |
| --- | --- |
| [PRD.md](PRD.md) | Learner requirements, acceptance criteria, and feature boundaries |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Component responsibilities, request pipelines, and runtime topology |
| [CODE_STYLE.md](CODE_STYLE.md) | Python, SQL, TypeScript, and React conventions |
| [DATABASE.md](DATABASE.md) | Tables, RLS policies, Storage rules, triggers, and migrations |
| [DESIGN SYSTEM.md](DESIGN%20SYSTEM.md) | Visual tokens, UI components, accessibility, and responsive layout rules |
| [SECURITY.md](SECURITY.md) | Auth boundaries, SSRF/file bounds, rate limits, rubric secrecy, and deletion |
| [TESTING.md](TESTING.md) | Offline suites, Playwright E2E, CI, hosted DB/model gates, and release checks |
| [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) | Dependency licenses, model revisions, and asset/sample provenance |
| [agent.md](agent.md) | Full chronological engineering log, contracts, verification results, and open tasks |
| [AGENTS.md](AGENTS.md) | Repository iteration and migration maintenance rules |
