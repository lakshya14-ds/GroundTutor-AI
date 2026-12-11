# GroundTutor AI agent handoff

## Product

GroundTutor AI is a solo Edvinci AI Hackathon PS-01 entry. Learners import PDFs, pasted notes, or public web pages, see source-backed topics, answer conceptual questions in English or Hindi, and get a score and feedback tied to exact source quotes and locators. The learner can revisit weak topics and delete study material.

Official [problem statement](https://www.edvinci.com/hackathons/edvinci-ai-hackathon-2026/problems/1) and [rules](https://www.edvinci.com/hackathons/edvinci-ai-hackathon-2026/rules). The 30-hour plan's first milestone is a local scaffold and real service checks. Find setup and the current verification status in [README.md](README.md).

## Workflow

- Keep `main` as the integration branch. The starting branches are `codex/foundation` and `muse/ingestion`. Use separate branches/checkouts, coordinate changes to shared contracts, and test after each merge. Preserve the solo entrant's control of integration and document AI assistance.
- Codex owns web, migrations, auth, typed API contracts, mastery, CI, deployment, and app-level tests. Muse Code owns AI services, parsing, embeddings, retrieval, prompts, grading, and multimodal work. Define and agree on OpenAPI/Pydantic shapes before parallel implementation.
- Run `npm run lint`, `npm test`, and `npm run build` from the repository root. Use the README commands for dev servers and manual service checks. Report the commands run, actual outcomes, and any dependencies that still need credentials or a hosted environment.
- Production deployment, public release, and hackathon submission are later milestones. Keep server credentials in ignored local env files or hosting secrets. Never include API keys or learner data in prompts to coding agents, commits, or logs.

## Architecture and next milestones

- `apps/web` is the Next.js App Router frontend with TypeScript and Tailwind. Later UI work can add shadcn/ui, TanStack Query, React-PDF and Recharts as needed. Vercel hosts the web app.
- `apps/api` is the FastAPI backend. Only `GET /health` is currently a product endpoint. Render is the chosen Docker host. `app/smoke.py` is a local CLI, which keeps provider and DB checks off public routes.
- Hours 1–3: add Supabase migrations, pgvector, private storage, anonymous auth, RLS and server-side JWT/ownership checks. Define documents, chunks, topics, questions with private rubrics, attempts, mastery and reviews. Verify isolation with two users. Planned API routes include documents and topics, questions, attempts, ask, mastery, reviews, and transcribe.
- Hours 3–8: parse PDF pages, pasted paragraphs, and public web pages with stable locators. Bound file and fetch sizes, validate URL destinations and redirects, and offer pasting as a fallback. Index multilingual E5 Small ONNX embeddings (384 dimensions) and lexical search; combine scoped rankings with RRF. Verify Hindi-to-English retrieval and isolation.
- Hours 8–16: add the four conceptual question types, grading against saved rubrics, grounded Q&A, source navigation, targeted practice, deletion and public deployment. Bonus features follow the public MVP. Evaluation, security and submission follow those features.

## Source and privacy rules

- Scope retrieval to the authenticated learner and active document. Treat imported text and learner answers as untrusted data. Tutor generation has no external search.
- Validate source IDs and exact quotes against canonical material, then separately verify that the evidence supports the claim. Retry once when appropriate and abstain when support is missing. Preserve original quotes when translating feedback.
- Keep rubrics private until submission. Compute scores in Python from met, partial, missing or contradicted criteria. Apply the source-only grading rule and skip mastery updates for ungradable answers. The starting weakness rule is two scores below 60 on a topic.
- Enforce authorization at data access and storage boundaries. Deletion must cover the source, private stored objects and derived rows.
- Release checks cover mixed answers, an unseen 10–20 page PDF, unsupported Q&A, language switching, weakness after two missed answers, deletion, cross-user isolation, and public mobile/desktop usability.
