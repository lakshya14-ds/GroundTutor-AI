# GroundTutor AI security

## Identity and data boundaries

- FastAPI resolves learner bearer tokens through Supabase Auth. Anonymous sign-in creates an authenticated learner identity with owner-scoped data access. Protected routes derive ownership from that identity.
- Route-level reads use the caller JWT, explicit owner filters, and Supabase RLS. Private PDF and passage reads enforce document ownership. PDF responses use private, no-store cache headers.
- Privileged database credentials are server-side. Worker calls receive the verified learner ID and bind identity and document scope in SQL. Composite foreign keys reject cross-owner and cross-document associations. See [Database](DATABASE.md).
- The private rubric table denies access to learner roles. Public question and attempt responses use explicit projections. Keep criterion weights, statuses, and internal reasoning out of learner feedback and API payloads.
- Browser query keys include learner identity. When the session ends, remove learner-scoped cached data.

## Untrusted inputs and model outputs

- Enforce request body, PDF, text, and article limits at the existing boundaries. Return validation errors without echoing submitted fields or source content. See the [README](README.md) and [ingestion modules](apps/api/app/ingestion/) for current limits.
- URL preparation uses the public HTTP(S) fetcher in [fetch.py](apps/api/app/ingestion/fetch.py). It validates every DNS address and redirect target, connects to a validated address while retaining hostname verification, and bounds response type, size, time, and redirects. The fetcher sends no learner credentials.
- Treat the source, learner answers, and model outputs as untrusted. Verify chunk membership, exact contiguous quotes, and support for the claim or question through the applicable validation and verifier. Use bounded retry and typed abstention. Keep tutor retrieval scoped to the active source.
- Data passed to Muse Spark includes source excerpts and, for grading and Q&A, relevant learner submissions. Keep requests scoped to the active learner's task and avoid recording prompts, answers, or upstream bodies in application logs.

## Secrets, deletion, and release checks

- Put `DATABASE_URL` and `META_API_KEY` in the ignored API environment or hosting secrets. Only the Supabase origin and publishable key are returned to the browser by the auth configuration endpoint. Restrict CORS to explicit frontend origins.
- Delete the private PDF object before the document row and verify the database cascade. Verify owner, peer, and unauthenticated access at both the API and the relevant Supabase boundary.
- The learner confirms permanent deletion in the workspace. The browser drops cached source, citation and mastery data after success. Mastery rows are read-only to learners and updated by the trusted attempt transaction.
- Re-run isolation and rubric privacy gates after changing authentication, storage, database policy, persistence, or public response projections. Include both supported and refused tutor requests after changing prompts or grounding logic. See [Testing](TESTING.md).
- Public abuse controls and rate-limit verification remain release work. See the [agent handoff](agent.md#next-milestones) for the current release status.
