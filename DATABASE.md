# GroundTutor AI database

Supabase provides PostgreSQL 17, Auth, and Storage. The versioned [migrations](supabase/migrations/) define the schema and privileges. Follow the [README](README.md#2-apply-supabase-migrations--enable-anonymous-auth) for local setup and hosted application.

## Relations

| Relation | Purpose and important constraints |
| --- | --- |
| `public.documents` | Root record owned by an `auth.users` identity. Contains title, source kind, status, and only the text or URL appropriate for the kind. PDFs point to a path derived from the owner and document IDs. |
| `public.chunks` | Canonical windows with a unique ordinal per document, one-based locators, and `extensions.vector(384)` embeddings. Application code emits exactly one locator family. The SQL constraint requires at least one locator. |
| `public.topics` | Extracted topic titles scoped to a document and learner. |
| `public.topic_evidence` | One row per topic and chunk. Composite foreign keys require the same document and owner on both sides. Exact topic quotes are validated during generation. The relation stores the mapping. |
| `public.questions` | Public prompts tied to a topic and scoped to its document and owner. Stores question kind, `en` or `hi`, server-selected `difficulty` (`easy`, `medium`, `hard`), and nullable `review_cycle_id` when created for a due spaced review. |
| `private.question_rubrics` | One JSONB rubric per question. The `v1` rubric contains criterion IDs, concepts, weights, and quote evidence. |
| `public.attempts` | A submitted answer, nullable score, learner-safe feedback JSONB, and `counted_for_adaptation` flag (at most one scored attempt per question via partial unique index). The `v1` feedback contains a summary and evidence. A numeric zero is a graded result. |
| `public.mastery` | One row per graded topic for graded and low-score counts, weakness flag, adaptive `difficulty` (`easy`, `medium`, `hard`), `high_streak`, `low_streak`, and update time. Two scores below 60 mark it weak. Two consecutive first-scored-per-question attempts `>= 80` raise difficulty and two `< 60` lower it, while `60..79` reset streaks and `null` scores skip both mastery and adaptation. |
| `public.ocr_pages` | One review row per scanned physical page: draft text, uncertain spans, status, and learner-confirmed text. Composite ownership foreign key cascades with the document. |
| `public.reviews` | One row per weak topic storing `due_at` (UTC), `stage` (`1`, `2`, `3` for 1/3/7-day intervals), `cycle_id` anti-replay UUID, and `updated_at`. Learner reads stay JWT/RLS-scoped and `GET /reviews` projects `topic_title`, `document_title`, `difficulty`, `interval_days`, and server-clock `is_due`. |

## Access and lifecycle

- Signed-in learners, including Supabase anonymous accounts, can select their own public rows under RLS. They can insert permitted document columns and delete owned documents subject to the storage policy. Learner roles have no write privileges on derived rows and no access to the private rubric schema.
- PDFs live in the private `study-materials` bucket at `{owner_id}/{document_id}/source.pdf`. Upload policy verifies an owned PDF document. The bucket accepts PDFs up to 8 MiB. Remove the object before deleting the document row. The public document delete policy enforces that order.
- Composite foreign keys tie derived rows to their owning document and learner. Document deletion cascades through chunks, topics, questions, rubrics, attempts, topic evidence, mastery, reviews, and OCR review pages.
- Documents carry a `needs_review` status while scan pages await learner decisions. Confirmed pages join the chunk set with their exact one-based numbers; skipped pages leave no text. Review decisions are idempotent and rejected once the document is ready.
- Trusted writers use parameterized, scoped SQL. Preparation serializes per document, and writes recheck relevant rows under locks. Status transitions use compare-and-swap. Chunk batches, topic/evidence batches, and question/rubric pairs each have a transactional write boundary.
- The attempt triggers acquire `topics`, `questions`, and (for scheduled reviews) `reviews` row locks in strict document-to-topic-to-question-to-review order, mark only the first scored attempt per question as `counted_for_adaptation`, atomically update mastery counts and adaptive difficulty (`difficulty`, `high_streak`, `low_streak`), create the initial `T + 1 day` review on the `is_weak` transition, and verify `reviews.cycle_id = q.review_cycle_id` and `reviews.due_at <= new.created_at` before advancing/resetting `(stage, due_at, cycle_id)` (raising `review_stale` otherwise). Backfills replay historical transitions deterministically under table locks before enabling triggers.
- Owner/document indexes support scoped reads. `chunks_content_fts` is a GIN index over `to_tsvector('simple', content)`. Vector search ranks exactly inside the scoped document set.

## Migration history

| Migration | Change |
| --- | --- |
| [20261211170000_study_foundation.sql](supabase/migrations/20261211170000_study_foundation.sql) | Creates the seven public learner relations, pgvector extension, private rubric table, RLS and grants, and the private PDF bucket and policies. |
| [20261211182013_retrieval.sql](supabase/migrations/20261211182013_retrieval.sql) | Adds the lexical index and owner-scoped topic evidence mapping. |
| [20261212100000_attempt_mastery.sql](supabase/migrations/20261212100000_attempt_mastery.sql) | Backfills mastery and maintains it transactionally when scored attempts are inserted. |
| [20261212110000_ocr_review.sql](supabase/migrations/20261212110000_ocr_review.sql) | Adds the `needs_review` document status and the owner-scoped, cascading OCR review table with learner read-only access. |
| [20261212130000_adaptive_difficulty.sql](supabase/migrations/20261212130000_adaptive_difficulty.sql) | Adds `difficulty` to questions and mastery, streak counters and `counted_for_adaptation` partial unique index, chronological backfill, and atomic adaptation triggers. |
| [20261212150000_spaced_repetition.sql](supabase/migrations/20261212150000_spaced_repetition.sql) | Adds `stage`, `cycle_id`, and `updated_at` to `public.reviews`, `review_cycle_id` to `public.questions`, deterministic `weak_at + 1 day` weak-topic backfill (`on conflict do nothing`), and atomic trigger scheduling (`1 -> 3 -> 7 -> 7` days on `>= 60`, `< 60` reset to `1` day, cycle replay lock). |

The migrations were applied to the hosted test project in the recorded milestones. Add a new versioned migration for subsequent changes. Verify the target project and run the corresponding schema and isolation gates in [Testing](TESTING.md). See [agent.md](agent.md) for applied environments and pending migration reviews.
