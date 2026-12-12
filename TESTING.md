# GroundTutor AI testing

Run commands from the repository root with the dependencies in the [README](README.md) installed. Use `npm.cmd` in PowerShell when the execution policy blocks `npm.ps1`.

## Local checks

```powershell
npm run lint
npm test
npm run build
uv run --directory apps/api --locked python -m scripts.check_ingestion
```

- Lint runs web ESLint and API Ruff. Tests run web TypeScript checking and the API Pytest suite. The build compiles the production web app.
- The offline Pytest suite uses fixtures and test doubles. It covers HTTP contracts (including shared Supabase pool header isolation), ingestion, scan bounds and review validation, retrieval logic, question, difficulty, duplicate-avoidance, and injected-clock spaced-repetition scheduling/seam/route contracts, topic validation, grading, Q&A, and voice validation. The standalone ingestion check exercises repeatable extraction and locators across all three source types.

## Model and hosted gates

Run a script with `uv run --directory apps/api --locked python -m scripts.<name>`. Use a disposable test environment for fixture writes and apply the migrations before running hosted gates. See the [README](README.md#retrieval-and-topics) for credential and model provisioning.

| Script | Dependencies | Check |
| --- | --- | --- |
| `check_chunking`, `check_e5_onnx` | Provisioned E5 artifacts | Window boundaries, offsets, token and vector contracts, and real ONNX behavior. |
| `check_isolation` | Test Supabase with anonymous auth, publishable key, and database connection | Two real learner identities, API and RLS isolation, private PDFs and passages, rubric privacy, mastery threshold and null-score behavior, deletion, and cleanup. |
| `check_retrieval` | Test Supabase with anonymous auth, database connection, and real E5 | Lexical, vector and fused retrieval with known English evidence and Hindi queries. |
| `check_retrieval_isolation` | Test Supabase with anonymous auth and database connection | Cross-owner and cross-document ranking and topic-evidence isolation with deterministic fixture vectors. |
| `check_topics` | Live Spark | Topic structure and exact quotations against a bounded fixture. |
| `check_questions` | Test Supabase and database, plus Spark for live phase | Question/rubric atomicity, abstention, privacy, and one terminal result for each of four question kinds in English and Hindi. |
| `check_grading` | Test Supabase and database, plus Spark for live phase | Scoring math, null score, stale evidence, privacy, and live grades against hand-labeled answers. |
| `check_qa` | Test database, plus Spark and real E5 for live phase | Scope and refusal projection, followed by cited supported answers and unsupported or instruction-only refusals. |
| `check_scans` | Fixtures only for phase A; test database, Spark key, and real E5 for the review flow; Spark for live transcription | Scan/photo planning, locators, uncertainty, and bounds offline; hosted review, confirm, retry, isolation, and deletion; live multimodal transcription of a scan and a photo. |
| `check_voice` | Fixtures only for phase A; test database for the seam; model key plus local speech synthesis for live transcription | WAV validation, bounds, provider doubles, and DTO boundary offline; hosted ownership, readiness, and zero persistence; live transcription of synthesized speech. |
| `check_adaptive` | Test Supabase and database, plus Spark for live phase | Server-selected difficulty (`easy`/`medium`/`hard`), score boundaries, first-scored-attempt-per-question rule, concurrent attempt serialization, duplicate avoidance/abstention, two-user/two-document isolation, deletion cleanup, and live generation across all three difficulty levels. |
| `check_reviews` | Test Supabase with anonymous auth, publishable key, and database connection | Clock-controlled initial `T+1d` schedule on weakness, 1/3/7/7-day cadence and `< 60` reset through PostgreSQL triggers, exact `0`/`59`/`60`/`null` boundaries, ordinary practice preservation, historical backfill idempotency, replay rejection and concurrent race mutex, two-learner/two-document isolation, and deletion cleanup. |
| `check_eval` | Phase 0: none. Phase 1: test Supabase + database. Phases 2–3: plus Spark key and real E5 | Fixed v1 grounding evaluation: frozen labeled answers, unseen 12-page PDF, EN→HI→EN switch, refusals, injection, fabricated citations; per-case records plus `J1`–`J5` metric finalization. |

Run the Spark and database smoke commands in the [README](README.md#live-smoke-checks) for dependency connectivity. Report skipped phases and live model variability explicitly. A fixture pass or healthy API does not establish that the deployed learner journey works.

## Browser and release checks

1. Start from a fresh browser session on desktop and mobile. Confirm anonymous sign-in, the empty library, import states, and recovery when a request fails.
2. Prepare notes, a public article, and an unseen text-based 10–20 page PDF. Include a blank PDF page to confirm physical page numbering. Verify the correct title, status, and topics. Import an image-only scanned PDF and a handwritten photo, review each page against its image, confirm edited text and skip one page, and verify the citations open the exact physical pages.
3. Generate and answer conceptual questions. Exercise English and Hindi, mixed-quality answers, and an ungradable submission. Confirm that each citation opens the correct page or highlights the exact passage and preserves original wording.
4. Ask a supported and an unsupported question in the same document. Verify that unsupported and instruction-only prompts yield a refusal without citations. Switch documents and confirm the study state follows the selection.
5. Check form labels, keyboard operation, citation focus, loading and error states, and usable layout at desktop and narrow mobile widths. Operate the review editor by keyboard alone and confirm the image, marked spans, and confirm/skip/retry controls at both widths. Record a spoken answer with a stubbed transcript, edit it, submit it, and confirm denial, cancel, and unsupported-browser fallbacks the same way.
6. Verify weakness after two scores below 60, null-score exclusion, adaptive difficulty transitions (`Medium` → `Hard` after two scores ≥ 80, `Medium` → `Easy` after two < 60, reload persistence, and source-switch isolation), **Due reviews** states (empty queue, `Overdue` vs `Due today` local-calendar labels, read-only upcoming items, source switch from `Start review`, graded completion showing next local due date and dropping count badge, return to ordinary practice, and keyboard operation), dashboard ordering, and targeted practice. Cancel deletion once, then confirm it for a disposable source. Verify removal of the source, stored PDF, mastery, reviews, and other derived rows. Use a separate learner for isolation.
7. For public release, repeat the flow in incognito through the deployed URL. Check hosting configuration and record the exact environment.

Record commands, environment, outcomes, failures, skips, and outstanding checks in [agent.md](agent.md) each iteration. On December 12 (hours 21–22 polish & deployment), the repo passed `npm run lint`, `npm test` (`259` API Pytests + TypeScript), `npm run build`, `git diff --check`, all 10 README/milestone `scripts.check_*` gates (with `check_adaptive`, `check_grading`, `check_qa`, `check_voice`, `check_scans` passing live Spark/Voice phases too), local Chrome incognito polish verification (`320/390/768/1440 px` + virtual mic + scan + Hindi + Due reviews + retry with deterministic doubles), before/after Chrome latency measurements (`due_reviews_open_ms` `861.4 -> 34.6 ms`; post-prepare metadata reload `3,415.8–4,541.3 ms -> 281.3–301.3 ms`; citation chunk fetch `731.7 -> 295.8 ms`), and deployed Chrome incognito checks on `1ff242d` (`https://project-3treb.vercel.app/` / `https://groundtutor-ai-api.onrender.com`). Real human-microphone speech, local Docker build, and later evaluation/security milestones (`22–26h`) remain unverified.
