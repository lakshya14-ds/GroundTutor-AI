# GroundTutor AI agent handoff

## Product

GroundTutor AI is a solo Edvinci AI Hackathon PS-01 entry. Learners import PDFs, pasted notes, or public web pages, see source-backed topics, answer conceptual questions in English or Hindi, and get a score and feedback tied to exact source quotes and locators. The learner can revisit weak topics and delete study material.

Official [problem statement](https://www.edvinci.com/hackathons/edvinci-ai-hackathon-2026/problems/1) and [rules](https://www.edvinci.com/hackathons/edvinci-ai-hackathon-2026/rules). Find setup and the current verification status in [README.md](README.md).

## Workflow

- Keep `main` as the integration branch. The starting branches are `codex/foundation` and `muse/ingestion`. Use separate branches/checkouts, coordinate changes to shared contracts, and test after each merge. Preserve the solo entrant's control of integration and document AI assistance.
- Codex owns web, migrations, auth, typed API contracts, mastery, CI, deployment, and app-level tests. Muse Code owns AI services, parsing, embeddings, retrieval, prompts, grading, and multimodal work. Define and agree on OpenAPI/Pydantic shapes before parallel implementation.
- Run `npm run lint`, `npm test`, and `npm run build` from the repository root. Use the README commands for dev servers and manual service checks. Report the commands run, actual outcomes, and any dependencies that still need credentials or a hosted environment.
- Update this handoff after each implementation iteration. Keep setup and configuration changes in sync with `README.md` and `.env.example`. Add migrations to `supabase/migrations` in chronological order.
- Production deployment, public release, and hackathon submission are later milestones. Keep server credentials in ignored local env files or hosting secrets. Never include API keys or learner data in prompts to coding agents, commits, or logs.

## Current contracts

- `apps/web` is the Next.js App Router frontend with TypeScript and Tailwind. Later UI work can add shadcn/ui, TanStack Query, React-PDF and Recharts as needed. Vercel hosts the web app.
- `apps/api` is the FastAPI backend and Render is its chosen Docker host. `app/contracts.py` is the typed interface, with live OpenAPI at `/openapi.json`. `GET /health` is public. Protected auth, documents, topics, mastery and reviews routes verify Supabase user JWTs. Question generation, grading, grounded Q&A and transcription have typed contracts and return HTTP 501 after ownership checks.
- `supabase/migrations/20261211170000_study_foundation.sql` defines the seven learner relations, private rubrics and the `study-materials` bucket. Chunks use `extensions.vector(384)` and one-based page/paragraph locators. Store relationships with their owning document and learner. A private rubric lives at `private.question_rubrics` and is server-only. Vector/lexical search and ingestion migrations belong to the next milestone.
- Data CRUD runs with the caller's JWT and the publishable key. Keep service-role or database access out of learner routes. Learners can submit pending documents and manage their own PDFs at `{user_id}/{document_id}/source.pdf`; derived rows are read-only to them. Delete PDFs before the document row. Composite foreign keys cascade document deletion to derived rows.
- `POST /documents` accepts JSON tagged with `kind` of `pdf`, `text` or `url`. PDFs use `content_base64` with a decoded 8 MiB limit, text uses `text` with a 100,000-character limit, and web imports use `url`. Every new source enters as `pending`. URL intake stores the address for later safe fetching, and PDF intake stores the private file before later extraction.

## Latest verification

- Hours 1–3 passed on December 11, 2026. The migration applied to the empty hosted project and the next CLI dry run found zero pending migrations. Hosted anonymous auth is enabled.
- `uv run --directory apps/api --locked python -m scripts.check_isolation` passed with two real anonymous learners. It verified FastAPI auth and ownership, direct Supabase isolation across all seven relations, private PDF access and deletion, rubric privacy and cascading cleanup. It also exercised text and URL intake.
- Web and API lint, TypeScript checks, seven Pytest tests and the web production build passed. Local Docker reset and public deployment remain unverified.

## Next milestones

- Hours 3–8: parse PDF pages, pasted paragraphs, and public web pages with stable locators. Bound file and fetch sizes, validate URL destinations and redirects, and offer pasting as a fallback. Index multilingual E5 Small ONNX embeddings (384 dimensions) and lexical search; combine scoped rankings with RRF. Verify Hindi-to-English retrieval and isolation.
- Hours 8–16: add the four conceptual question types, grading against saved rubrics, grounded Q&A, source navigation, targeted practice, deletion and public deployment. Bonus features follow the public MVP. Evaluation, security and submission follow those features.

## Source and privacy rules

- Scope retrieval to the authenticated learner and active document. Treat imported text and learner answers as untrusted data. Tutor generation has no external search.
- Validate source IDs and exact quotes against canonical material, then separately verify that the evidence supports the claim. Retry once when appropriate and abstain when support is missing. Preserve original quotes when translating feedback.
- Keep rubrics private until submission. Compute scores in Python from met, partial, missing or contradicted criteria. Apply the source-only grading rule and skip mastery updates for ungradable answers. The starting weakness rule is two scores below 60 on a topic.
- Enforce authorization at data access and storage boundaries. Deletion must cover the source, private stored objects and derived rows.
- Release checks cover mixed answers, an unseen 10–20 page PDF, unsupported Q&A, language switching, weakness after two missed answers, deletion, cross-user isolation, and public mobile/desktop usability.
