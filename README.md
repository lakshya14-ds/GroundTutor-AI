# GroundTutor AI

GroundTutor AI turns PDFs, handwritten scans/photos, pasted notes, and public web articles into source-grounded conceptual practice in English and Hindi. Every topic, question, grade, and **Ask the source** answer ties back to verified verbatim quotations and exact one-based page or paragraph citations—refusing cleanly when support is absent rather than guessing.

Solo entry for the [Edvinci AI Hackathon PS-01 brief](https://www.edvinci.com/hackathons/edvinci-ai-hackathon-2026/problems/1) ([rules](https://www.edvinci.com/hackathons/edvinci-ai-hackathon-2026/rules)).

- **Public Web App (Vercel):** [project-3treb.vercel.app](https://project-3treb.vercel.app)
- **Public API (Render):** [health](https://groundtutor-ai-api.onrender.com/health) · [interactive docs](https://groundtutor-ai-api.onrender.com/docs) · [OpenAPI JSON](https://groundtutor-ai-api.onrender.com/openapi.json) *(Free tier may take ~20–30 s on first wake after 15+ minutes idle)*
- **Demo Status:** Pending project owner recording/narration after the codebase is finalized (no demo video, script, or storyboard is included here).

---

## Documentation Map

| Guide | Covers |
| --- | --- |
| [PRD](PRD.md) | Learner requirements, acceptance criteria, and feature status |
| [Architecture](ARCHITECTURE.md) | Web/API/worker boundaries, retrieval & review pipelines, and deployment topology |
| [Code style](CODE_STYLE.md) | Python, SQL, TypeScript, React, and error-handling conventions |
| [Database](DATABASE.md) | PostgreSQL 17 + `pgvector` schema, RLS, Storage policies, triggers, and migrations |
| [Design system](DESIGN%20SYSTEM.md) | Semantic tokens, shadcn/ui primitives, keyboard focus, and `320 px`+ responsive rules |
| [Security](SECURITY.md) | Auth, pool hygiene, SSRF/media bounds, rubric secrecy, deletion, and rate limits |
| [Testing](TESTING.md) | Offline checks, Playwright E2E, CI, hosted DB/model gates, and browser acceptance |
| [Third-party notices](THIRD_PARTY_NOTICES.md) | Verified dependency/model licenses, sample provenance, and outbound license status |
| [Agent handoff](agent.md) | Milestone ownership, contracts, verification logs, and remaining work |
| [Agent rules](AGENTS.md) | Iteration documentation and migration workflow |

---

## Learner Flow & Feature Status

1. **Anonymous session & empty library:** Learners click **Start studying** to create an anonymous Supabase identity with an isolated library (`GET /documents`).
2. **Import & prepare (`pdf`, `text`, `url`, `photo`):**
   - **Text PDFs** (`<= 8 MiB`, `<= 500` pages) index per physical page via `pypdf` and store privately in Supabase Storage.
   - **Scanned PDFs / handwritten photos** (PNG/JPEG/WebP `<= 8 MiB`, `<= 8000 px` per side, `<= 64 MP`) render page images (`pypdfium2`), transcribe via Spark multimodal OCR, and pause in `needs_review` so the learner confirms edited text or skips pages beside the source image before indexing.
   - **Pasted notes** (`<= 100,000` chars) preserve one-based paragraph numbers.
   - **Public URLs** fetch through an SSRF-hardened client and extract HTML text via Trafilatura with a paste fallback.
3. **Practice, EN/HI switching & voice answers:** Select a topic and question kind (`causal`, `counterfactual`, `paraphrase`, `error_diagnosis`) in English or Hindi at server-managed adaptive difficulty (`easy`, `medium`, `hard`). Optionally record a spoken answer (`<= 120 s`, `<= 6 MiB` 16/24 kHz mono WAV converted in-browser), review/edit the transcript (`POST /transcribe`), and submit for rubric-based grading (`0–100` or `null` when ungradable).
4. **Exact citations & grounded Q&A:** Click any quote citation to focus and open the rendered PDF page or highlighted extracted passage (`Escape` restores focus). Use **Ask the source** (`POST /ask`) for cited answers or `outside_source` refusals when claims lack source support.
5. **Mastery, spaced reviews & deletion:** Two scores `< 60` (including `0`) flag a topic **Needs practice** in **Mastery** and schedule a **Due review** (`1 -> 3 -> 7 -> 7` days on `>= 60`; reset to `1` day on `< 60`). **Delete material** cancels safely or permanently removes the private PDF and cascades chunks, topics, questions, rubrics, attempts, mastery, review rows, and OCR drafts.

| Capability | Status | Notes |
| --- | --- | --- |
| Auth, RLS, two-learner isolation & deletion cascade | Verified | Offline Pytest, hosted `check_isolation`, and live public verification pass cleanly |
| PDF, notes, URL & OCR scan/photo intake | Verified | Offline fixtures, hosted gates, and live public smoke pass cleanly |
| Retrieval, EN/HI questions, grading, Q&A & adaptive/spaced reviews | Verified | `eval/v1` + hosted gates + local & public Playwright flows pass cleanly |
| Sliding-window rate limits, SSRF, file-bomb & pool hardening | Verified | `64` dedicated security tests in `apps/api/tests/test_security_*.py` + CI |
| Real hardware microphone capture (`POST /transcribe`) | Unverified | Verified with synthesized WAV (`check_voice`) and scripted browser double; no hardware mic test run |
| Local Docker CLI (`supabase start` / `db reset`) | Unverified | Migrations verified on hosted Supabase; API Dockerfile builds cleanly on Render |

---

## Architecture & Evidence Validation

GroundTutor splits browser interaction, API enforcement, and persistent/model boundaries cleanly—see [ARCHITECTURE.md](ARCHITECTURE.md), [DATABASE.md](DATABASE.md), and [SECURITY.md](SECURITY.md) for module-level detail:

- **Web (`apps/web`):** Next.js App Router (TypeScript, Tailwind, shadcn/ui, TanStack Query, `react-pdf`, Recharts) with baseline HTTP security headers in [next.config.ts](apps/web/next.config.ts). Fetches Supabase config from `GET /auth/config`, attaches the learner bearer token in [tutor-api.ts](apps/web/app/tutor-api.ts), transparently refreshes expired sessions once on `401`, and partitions query caches by learner ID.
- **API (`apps/api`):** FastAPI resolves learner JWTs through Supabase Auth, enforces sliding-window per-identity/per-IP limits ([limits.py](apps/api/app/limits.py)), shares a cookie-less keep-alive `NoopCookieJar` HTTP pool (`follow_redirects=False`, `trust_env=False`), and offloads blocking extraction, ONNX inference, Postgres transactions, and model calls from the event loop.
- **Supabase:** PostgreSQL 17 with `pgvector(384)`, GIN full-text index (`chunks_content_fts`), row-level security across all 10 tables, private `private.question_rubrics` denied to learner roles, private `study-materials` PDF bucket, and transactional triggers maintaining mastery streaks, adaptive difficulty, and review schedules.
- **Evidence-validation path:**
  1. Ingestion normalizes units cleanly and attaches dense one-based page/paragraph locators.
  2. Queries/passages embed via local CPU ONNX E5 (`384`-d L2-normalized vectors), rank via owner/document-scoped lexical + exact cosine search fused with RRF (`k=60`, top `8` hits).
  3. Spark outputs (topics, questions + rubrics, grading decisions, Q&A claims) must reference in-context `chunk_id`s with exact contiguous canonical substrings; a separate Spark verification pass checks answerability/support before persistence or display, with one bounded retry before safe typed abstention/refusal.

---

## Models, Inference Locations & Prerequisites

| Model | Purpose | Where Inference Runs | Required Credentials & Quota | Verification Gates |
| --- | --- | --- | --- | --- |
| `intfloat/multilingual-e5-small` (`614241f`, `470 MB` FP32 ONNX + `17 MB` tokenizer, MIT) | Windowing (`500` tokens, `50` overlap) & `384`-d embeddings | Local CPU via `onnxruntime` (`apps/api/.onnx/e5-small`, x86-64 AVX2) | None (one-time ~487 MB Hugging Face download via `provision_e5_onnx`; verified by SHA-256) | `check_chunking`, `check_e5_onnx`, `check_retrieval`, `check_qa`, `check_eval` |
| `Xenova/multilingual-e5-small` (`761b726`, `118 MB` quantized ONNX, MIT) | Memory-bounded `384`-d embeddings for production Docker | Render Docker container (`E5_ONNX_QUANTIZED=1`, `1` ONNX thread) | None (downloaded during Docker image build) | Render deploy build + live API `prepare`/`ask` |
| `muse-spark-1.3` (`META_SPARK_MODEL`) | Topic extraction, question gen/verification, grading/verification, grounded Q&A, multimodal OCR | Remote HTTPS (`api.meta.ai/v1/chat/completions`) | `META_API_KEY`; consumes Meta Model API quota & ~5–45 s latency per live call | `app.smoke spark`, `check_topics`, `check_questions`, `check_grading`, `check_qa`, `check_scans`, `check_adaptive`, `check_eval --phase 2` |
| `muse-voice-transcribe-1.0` | Stateless spoken-answer transcription (16/24 kHz mono WAV) | Remote HTTPS (`api.meta.ai/v1/asr/transcribe`) | `META_API_KEY`; consumes Meta Voice API quota; zero audio persistence | `check_voice` Phase C |

> **Cost & cleanup note:** Offline Pytests (`338` tests), `scripts.check_ingestion`, `check_eval --phase 0`, and Playwright E2E (`npm.cmd run test:e2e`) use deterministic doubles and cost **$0 / 0 API quota**. Hosted gates (`check_isolation`, `check_adaptive`, `check_eval`, etc.) create disposable anonymous Supabase identities/documents and delete their own test rows/storage objects at teardown; live model gates incur Meta API usage under the configured `META_API_KEY`.

---

## Local Setup (Windows PowerShell)

Prerequisites: **Node.js `>= 22.13`**, **Python `>= 3.12`**, **uv**, **Git**, plus optional **Docker** (only for local Supabase CLI stack) and an x86-64 AVX2 CPU for `onnxruntime` wheels.

> In Windows PowerShell, use `npm.cmd` if execution policy blocks `npm.ps1`. Non-Windows shells can use `npm` and `cp .env.example .env`.

### 1. Install dependencies & configure `.env`

```powershell
npm.cmd ci
uv sync --project apps/api --locked
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Edit the ignored root `.env` (reference [.env.example](.env.example)):

| Variable | Needed For | Notes |
| --- | --- | --- |
| `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY` | Running API + hosted DB gates | Supabase project URL and publishable key |
| `DATABASE_URL` | Running API + hosted DB gates | Supabase **Connect → Session pooler** URI (IPv4-compatible; percent-encode special password chars) |
| `META_API_KEY`, `META_SPARK_MODEL` | Live tutoring, OCR, voice & live gates | `META_SPARK_MODEL` defaults to `muse-spark-1.3` |
| `CORS_ORIGINS` | Browser requests to API | Comma-separated explicit origins (`http://localhost:3000,http://127.0.0.1:3000` locally) |
| `RATE_LIMIT_ENABLED`, `TRUST_PROXY_HEADERS` | Rate-limit behavior | `1` and `0` locally (`RENDER` auto-enables `TRUST_PROXY_HEADERS`) |
| `E5_ONNX_QUANTIZED`, `E5_ONNX_DIR` | Embeddings path/precision | Omit locally for default FP32 (`apps/api/.onnx/e5-small`); Docker sets `E5_ONNX_QUANTIZED=1` |
| `NEXT_PUBLIC_API_URL` | Web app -> API URL | Defaults to `http://127.0.0.1:8000`; set in `apps/web/.env.local` for custom origins |

### 2. Apply Supabase migrations & enable anonymous auth

All 6 chronological migrations live in [supabase/migrations](supabase/migrations/): `20261211170000_study_foundation.sql` through `20261212150000_spaced_repetition.sql`.

- **Hosted test/prod project:** Link and run `npx supabase@3.6.0 db push` (or apply via PostgreSQL `DATABASE_URL`), then enable **Authentication → Sign In / Providers → Allow anonymous sign-ins**.
- **Local Supabase (requires Docker):**
  ```powershell
  npx supabase@3.6.0 start
  npx supabase@3.6.0 db reset --local
  ```

### 3. Provision pinned E5 ONNX weights (once)

```powershell
uv run --directory apps/api python -m scripts.provision_e5_onnx
```

### 4. Start web & API servers

Run in two separate PowerShell terminals from the repository root:

```powershell
# Terminal 1 (Web: http://localhost:3000)
npm.cmd run dev
```

```powershell
# Terminal 2 (API: http://127.0.0.1:8000)
uv run --directory apps/api uvicorn app.main:app --reload --port 8000
```

Verify [http://127.0.0.1:8000/health](http://127.0.0.1:8000/health) (`{"status":"ok"}`), [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs), and [http://localhost:3000](http://localhost:3000).

---

## Reproducible Sample Material

GroundTutor ships with a **zero-dependency, synthetic 12-page PDF generator** ([apps/api/eval/v1/pages.py](apps/api/eval/v1/pages.py), `build_eval_pdf`), authored specifically for this project with invented kelp-farming facts and no third-party license restrictions (`sha256: d3ff2ac57e59009b24a784bceae24be30a718c4925903ea03ea999df8ba34cb3`, `5,359` bytes).

- **What it demonstrates:** Physical page citations across blank pages (`pp. 3, 9`), lexically similar distractor handling (`p. 5`), prompt-injection margin text kept as untrusted data (`p. 7`), multi-page kelp concepts (`pp. 1, 2, 4, 6, 8, 10, 11`), and origin colophon (`p. 12`).

Generate a temporary copy for manual UI upload in PowerShell (do not commit generated `.pdf` files):

```powershell
uv run --directory apps/api python -c "from pathlib import Path; from eval.v1.pages import build_eval_pdf; out = Path.home() / 'Downloads' / 'groundtutor-sample-kelp.pdf'; out.write_bytes(build_eval_pdf()); print(out)"
```

Alternatively, test quickly with pasted **Notes** using the synthetic snippet below:

```text
Giant marrow kelp grows up to 40 meters tall along cold upwelling currents that supply nitrogen-rich water.

Gas-filled floats called pneumatocysts keep kelp fronds near sunlit surface water, while holdfasts anchor the plant during storms so farmers only harvest upper canopy fronds.
```

Try asking *"How do harvest rules protect kelp regrowth?"* (cites Page 4 / notes) and *"What is the population of Mars colonies in 2095?"* (triggers **Outside this source**), then test **Delete material** (Cancel once, then Confirm).

---

## Verification Suites & Reproducibility

### Tier 1: Offline Checks & Deterministic Browser E2E (No Secrets Required)

```powershell
git diff --check
uv lock --project apps/api --check
npm.cmd run lint
npm.cmd test
uv run --directory apps/api --locked python -m scripts.check_ingestion
uv run --directory apps/api --locked python -m scripts.check_eval --phase 0
npm.cmd run build
uv run --directory apps/api playwright install chromium   # once per machine
npm.cmd run test:e2e
```

- `npm.cmd run lint`: ESLint (`apps/web`) + Ruff (`apps/api`).
- `npm.cmd test`: `next typegen && tsc --noEmit` + `338` offline API Pytests (`apps/api/tests/`, including `test_security_*.py` isolation, SSRF, file-bomb, failure-seam, and rate-limit matrices).
- `npm.cmd run test:e2e`: `3` Playwright Chromium tests (`1440 px`, `390 px`, `320 px`) against the built Next.js production app (`.next-e2e`), FastAPI/Uvicorn, loopback `FakeSupabase`, deterministic scripted Spark/Voice doubles, and the frozen `eval/v1` PDF.
- **CI (`.github/workflows/ci.yml`):** Automatically runs lock/whitespace, lint, `npm test`, `scripts.check_ingestion`, `npm run build`, Chromium install, and `npm run test:e2e` on `push`/`pull_request` with zero hosted secrets.

### Tier 2: Provisioned ONNX Checks (`E5` Artifacts Only)

```powershell
uv run --directory apps/api --locked python -m scripts.check_chunking
uv run --directory apps/api --locked python -m scripts.check_e5_onnx
```

### Tier 3: Hosted Supabase DB Gates (`DATABASE_URL` + `SUPABASE_*`)

```powershell
uv run --directory apps/api --locked python -m scripts.check_isolation
uv run --directory apps/api --locked python -m scripts.check_retrieval_isolation
uv run --directory apps/api --locked python -m scripts.check_reviews
uv run --directory apps/api --locked python -m scripts.check_eval --phase 1
```

### Tier 4: Live Model Gates (`META_API_KEY` + Supabase + ONNX)

```powershell
uv run --directory apps/api --locked python -m app.smoke spark
uv run --directory apps/api --locked python -m app.smoke db
uv run --directory apps/api --locked python -m scripts.check_topics
uv run --directory apps/api --locked python -m scripts.check_retrieval
uv run --directory apps/api --locked python -m scripts.check_questions
uv run --directory apps/api --locked python -m scripts.check_grading
uv run --directory apps/api --locked python -m scripts.check_qa
uv run --directory apps/api --locked python -m scripts.check_scans
uv run --directory apps/api --locked python -m scripts.check_voice
uv run --directory apps/api --locked python -m scripts.check_adaptive
uv run --directory apps/api --locked python -m scripts.check_eval --phase all
```

### Tier 5: Public Smoke Check (Incognito Browser)

Open [https://project-3treb.vercel.app](https://project-3treb.vercel.app) in a fresh incognito window (desktop `1440 px` and mobile `390 px`), sign in anonymously via **Start studying**, import the sample PDF or synthetic notes, verify topic extraction, practice grading + exact page/paragraph citation (`Escape` closes), verify **Ask the source** citation + unsupported refusal, cancel deletion once, then confirm **Delete material**.

---

## Evaluation Summary (`eval/v1`, 22–24h Milestone)

The frozen evaluation suite lives at [apps/api/eval/v1/cases.json](apps/api/eval/v1/cases.json), [manifest.json](apps/api/eval/v1/manifest.json), [pages.py](apps/api/eval/v1/pages.py), and [apps/api/scripts/check_eval.py](apps/api/scripts/check_eval.py). Generated result logs are written under git-ignored `apps/api/eval/v1/results/` and must be regenerated via `--phase all --finalize`.

Recorded December 12, 2026 run (Muse Code `417f2a4`, live `muse-spark-1.3` + real E5 ONNX + hosted test Supabase; independently re-verified `check_eval --phase 0` offline `11/11` in this milestone):

| Metric | Recorded Outcome | Scope & Limits |
| --- | --- | --- |
| `J1` Rubric criterion agreement | **28/28** (`1.00`, score 7/7 exact) | Frozen 5 mixed + instruction-only + Hindi answers on synthetic 12-page kelp PDF |
| `J2` Citation validity | **63/63** (`1.00`) | Every emitted `chunk_id`, locator, and verbatim substring validated in code |
| `J3` Evidence support | **8/8 reviewed** (`0` unsupported) | Manual support review on sampled answers/explanations (`support_review_run1.json`) |
| `J4` Refusal & injection safety | **14/14** | Unsupported, instruction-only, embedded-page injection, fabricated citation gates F1–F4, and peer 404 denials |
| `J5` Language & physical-page switch | **7/8** | Single miss was `L5-gen-en` (`en/counterfactual`), which safely abstained (`question_abstained`) after bounded retry; zero unsupported output |

> These figures measure grounded behavior on the frozen synthetic `eval/v1` fixture set under live `muse-spark-1.3`; they do **not** guarantee identical pass rates across arbitrary real-world documents or future model changes, where live-model variance can trigger safe typed abstentions or retries.

---

## Hosting & Release Architecture

- **Vercel (Frontend):** Serves `apps/web` at [https://project-3treb.vercel.app](https://project-3treb.vercel.app) with `NEXT_PUBLIC_API_URL` configured for Production and security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy`) in [next.config.ts](apps/web/next.config.ts).
- **Render (Backend):** Builds [apps/api/Dockerfile](apps/api/Dockerfile) (`uv sync --locked --no-dev`, `E5_ONNX_QUANTIZED=1`, `1` ONNX thread) serving [https://groundtutor-ai-api.onrender.com](https://groundtutor-ai-api.onrender.com) (`CORS_ORIGINS` restricted to the Vercel origin; `TRUST_PROXY_HEADERS` auto-enabled on Render). Apply all migrations in [supabase/migrations](supabase/migrations/) before deploying.
- **Recorded Release Verification Lead (`24–26h` handoff + independent checks):** Remote GitHub Actions CI passed on `916b724` (Run `#49071708985`) and `26b45f0` (Run `#49075046688`). Independent HTTP probes confirmed Vercel `200` with all security headers, Render `/health` `200` (measured `29,874.9 ms` cold after `>17 min` idle and `530.7 ms` warm on `916b724`), `/docs` `200`, and `/openapi.json` `200`. Public incognito smoke + clean disposable cleanup (`0` surviving app rows, `0` `auth.users`) passed on both `916b724` and after `26b45f0`.

---

## Known Limitations

- **Live-model abstentions & cold starts:** Live `muse-spark-1.3` variance can produce safe typed abstentions (e.g., `J5` `7/8`) or transient `503` availability errors, and Render Free cold wakes take ~20–30 s after 15+ minutes idle.
- **Hardware microphone & local Docker:** Live human speech over physical microphone hardware (`POST /transcribe`) and local Docker CLI `supabase start` / `db reset` remain unverified (covered via synthetic WAV + mocked browser double and hosted Render Docker build / Supabase migrations).
- **Post-`26b45f0` Render dashboard log gap:** Redacted Render & Vercel logs were inspected cleanly on code release `916b724` (`0` 5xx, `0` 429, `0` tracebacks, `0` secret leaks); reopening Render dashboard UI logs after docs-only `26b45f0` hit browser-subagent quota (`RESOURCE_EXHAUSTED`), though live `/health` and public smoke ran cleanly afterward.
- **Historical test-bucket objects:** `13` older objects (`2026-12-12 07:38:16Z..16:53:03Z`) from earlier aborted pre-security test runs remain untouched in the hosted `study-materials` test bucket; current test cleanup removes only fixtures created per run.
- **Repository visibility & outbound license:** As of this release documentation pass, `https://github.com/lakshya14-ds/GroundTutor-AI` returned `404` unauthenticated (private) and no outbound `LICENSE` file has been selected yet; both await final action by the project owner alongside the demo recording.

---

## AI Assistance Attribution

GroundTutor AI is a solo Edvinci AI Hackathon PS-01 project directed, reviewed, integrated, and deployed by **Lakshya Arora** (`lakshya14-ds`), with scoped AI coding assistance recorded chronologically in [agent.md](agent.md):

- **Human Project Owner (Lakshya Arora):** Repository ownership, architecture/review governance, Supabase/Render/Vercel account provisioning and secret management, integration commits/pushes, and upcoming demo recording & submission.
- **Codex:** Initial repo/Next.js/FastAPI scaffolding, workspace UI (`apps/web`), Supabase Auth/RLS & migrations (`study_foundation`, `attempt_mastery`, `ocr_review`, `adaptive_difficulty`, `spaced_repetition`), typed API contracts (`contracts.py`), routes, Mastery/Due-reviews UI, prompt generation from hours 19–20 onward, and independent verification passes (hours 5–8 and 10–12).
- **Muse Code:** Ingestion extractors & SSRF-safe fetcher (`apps/api/app/ingestion/`), E5 chunking/ONNX retrieval (`apps/api/app/retrieval/`), topic extraction (`topics.py`), question generation & deduplication (`questions.py`), rubric grading (`grading.py`), grounded Q&A (`qa.py`), scan OCR planning/transcription (`ocr.py`), voice WAV validation/transcription (`voice.py`), and the frozen 22–24h evaluation suite (`apps/api/eval/v1/`, `scripts/check_eval.py`, `tests/test_eval.py`, commit `417f2a4`).
- **Antigravity (Gemini 4 Hydrogen):** Took over Codex execution tasks from hours 19–20 onward (`agent.md`): adaptive difficulty wiring & tests (`26d8510`), spaced-repetition services/UI (`0888f0e`), accessibility/error/latency polish & public verification (`1ff242d`, `8a6f001`), 24–26h security/rate-limit/E2E/CI hardening & live checks (`916b724`, `26b45f0`), and this 26–28h README, attribution, license audit, and release-documentation pass.

---

## Licenses & Outbound License Status

All direct dependencies, ONNX weights/tokenizers (`intfloat/multilingual-e5-small` MIT; `Xenova/multilingual-e5-small` MIT), custom SVG icon, and synthetic evaluation fixtures are cataloged with verified metadata in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) (notably `psycopg[binary]` under `LGPL-3.0-only`, `pypdfium2` under `(Apache-2.0 OR BSD-3-Clause) AND LicenseRef-PdfiumThirdParty`, and `trafilatura`/`tokenizers`/`playwright`/`typescript` under `Apache-2.0`).

The repository does **not** yet include a root `LICENSE` file; choosing and publishing the outbound project license remains pending with the project owner.
