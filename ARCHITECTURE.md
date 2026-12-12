# GroundTutor AI architecture

GroundTutor is a monorepo with a Next.js web app, a FastAPI service, and a Supabase project. The API owns study rules and authorization. The web app owns the learner interaction and renders public API responses.

| Component | Responsibilities | Entry points |
| --- | --- | --- |
| Web | Anonymous session bootstrap, material library, import, practice, Q&A, citation viewer, scan review, voice answers | [page.tsx](apps/web/app/page.tsx), [tutor-workspace.tsx](apps/web/app/tutor-workspace.tsx), [study-session.tsx](apps/web/app/study-session.tsx), [review-panel.tsx](apps/web/app/review-panel.tsx), [voice-recorder.tsx](apps/web/app/voice-recorder.tsx) |
| Web API client | Adds the current learner bearer token, handles transport errors, and types the fields the UI consumes | [tutor-api.ts](apps/web/app/tutor-api.ts) |
| API | Request validation, authentication, ownership checks, public response projection and error mapping | [main.py](apps/api/app/main.py), [routes.py](apps/api/app/routes.py), [contracts.py](apps/api/app/contracts.py), [supabase.py](apps/api/app/supabase.py) |
| Tutor workers | Extraction, scan review, indexing, question generation, grading, Q&A, and voice transcription. Blocking work runs off the request event loop | [tutor.py](apps/api/app/tutor.py), [indexing.py](apps/api/app/indexing.py), [ingestion](apps/api/app/ingestion/), [retrieval](apps/api/app/retrieval/), [ocr.py](apps/api/app/ocr.py), [voice.py](apps/api/app/voice.py) |
| External services | Supabase Auth, PostgreSQL with pgvector, private PDF storage, Meta Muse Spark for model calls, and Meta Voice Transcribe for spoken answers | [Database](DATABASE.md), [setup and hosting](README.md#hosting-setup) |

## Import and prepare

1. The browser reads `GET /auth/config`, starts a Supabase anonymous session, and sends the session's bearer token with protected API calls. FastAPI resolves the identity via Supabase Auth.
2. `POST /documents` creates a pending source. Notes and URLs are recorded in the document row. A PDF goes to the private bucket, with cleanup attempted if upload fails. A photo upload is an intake-only kind: the API validates the image and stores a normalized one-page private PDF, so citations, review, and deletion reuse the PDF path.
3. `POST /documents/{id}/prepare` checks ownership and reads the source. A worker takes a per-document advisory lock. It extracts canonical text, windows each extraction unit, embeds the windows, and saves chunks. It then extracts topics with Spark from a bounded sample across the source and stores validated topic evidence.
4. PDF pages with a usable text layer index directly. Pages without one are rendered and transcribed through learner review: preparation parks the source in `needs_review`, and only confirmed text joins the chunk set on resume. Skipped pages contribute nothing. The source becomes ready after the topic and evidence write. Preparation can be retried after failure or interruption. Preparing a ready source returns its existing state.

## Retrieval and tutor flows

- PDF extraction follows physical pages. Notes follow blank-line-separated paragraphs. Web articles follow extracted lines. All locators are one-based and stay attached to split units.
- Windows use up to 500 source tokens with a 50-token overlap. Chunk IDs are stable for unchanged document, ordinal, and content. Multilingual E5 Small runs locally through CPU ONNX Runtime and returns 384-dimensional normalized vectors. Passage and query inputs use their respective E5 prefixes.
- Active-document retrieval filters both lexical and exact cosine rankings by owner and document before applying reciprocal rank fusion. The default result limit is eight hits. Question generation starts from saved topic evidence and can expand its context within the same source.
- [questions.py](apps/api/app/questions.py) validates question and rubric structure, evidence membership, exact quotations, and answerability. Question generation receives the server-selected difficulty (`easy`, `medium`, `hard`) and recent topic prompts from [indexing.py](apps/api/app/indexing.py), avoids exact and near-duplicate rephrasings with one bounded retry, and commits the question and its private rubric together.
- [grading.py](apps/api/app/grading.py) checks the saved rubric and revalidates evidence, then uses model-assessed criteria and Python score computation. An attempt insert updates mastery and adaptive difficulty (`difficulty`, `high_streak`, `low_streak`) in the same database transaction for a scored answer, counting only the first scored attempt per question toward difficulty changes. Ungradable attempts persist with a null score and skip mastery and adaptation. The workspace refreshes Mastery and topics after a scored answer and displays server-confirmed topic and question difficulty.
- Mastery reads use the learner JWT. The dashboard links directly to the selected source and topic, and deletion removes the private object before the document cascade and clears scoped browser queries.
- [qa.py](apps/api/app/qa.py) uses active-document retrieval and returns a cited answer or an `outside_source` refusal. It does not persist conversation history.
- Citation buttons call owner-scoped endpoints for PDF bytes or canonical passages. The PDF viewer loads on demand. The passage viewer highlights the exact quote.
- Scan review persists one row per physical page with draft text, uncertain spans, and confirmed text. Review reads are owner-scoped; confirm, skip, and retry run through the trusted seam under the document advisory lock. Only confirmed pages join chunks, topics, questions, grading, and Q&A, keeping their exact one-based page numbers. Photo citations open page 1 of the stored one-page PDF.
- Voice answers record in the browser, convert locally to 16 kHz mono WAV, and transcribe through one owner-scoped stateless call. The transcript lands in the existing answer textarea for review; grading still happens only through an explicit `POST /attempts`. Audio is never persisted, and recording alone creates no attempt.

## Runtime and operations

- Supabase is the data and identity host. Vercel and Render serve the web and API. The Render Docker image provisions a pinned, quantized export of multilingual E5 Small, with a small embedding batch and one ONNX worker thread to fit the free instance. The API host needs server-side database and model credentials.
- `GET /health` reports API liveness. Use the separate database, model, and browser gates in [Testing](TESTING.md) to verify dependencies and workflows.
- Treat [Pydantic contracts](apps/api/app/contracts.py) and the running API's `/openapi.json` as the wire contract. Treat [versioned migrations](supabase/migrations/) as the schema contract. See [agent.md](agent.md) for the current integration status and ownership.
