# GroundTutor AI code style

## Shared conventions

- Keep product logic close to its existing owner. Put HTTP validation in API contracts and routes, model validation in the tutor service modules, and trusted reads and writes in the existing indexing and persistence functions.
- Use the domain terms document, chunk, topic, question, attempt, mastery, and review consistently. Use the existing wire keys such as `document_id`, `chunk_id`, and `page_number` across Python and TypeScript.
- When changing a request or response, update the Pydantic contract, route projection, and web consumer together. Verify the normal entry point and cover behavior for any previously stored records affected by the change.
- Keep learner-visible errors actionable and use stable machine-readable codes for typed tutor failures. Preserve original quote text, one-based locators, and the distinction between a null score and zero.

## Python and SQL

- Use Python 3.12+, type annotations for service and API boundaries, and explicit request/response models. Keep app imports under `app.*` and put tests in [apps/api/tests](apps/api/tests/).
- Keep route handlers focused on authentication, scoped reads, and response shaping. Dispatch blocking database, model, and parsing work through the existing off-thread pattern.
- Validate model output before persistence. Reuse typed service errors and learner-safe projections. Keep privileged SQL parameterized and pass verified learner identity and the relevant document scope explicitly.
- Use explicit SQL column lists at persistence and projection boundaries. Preserve composite ownership foreign keys, RLS, and transaction behavior. Add a new timestamped migration for schema changes. See [Database](DATABASE.md).
- Use the current Ruff configuration in [pyproject.toml](apps/api/pyproject.toml) and update [Testing](TESTING.md) when the verification process changes.

## TypeScript, React, and CSS

- Keep route and layout components server-rendered by default. Use client components for browser auth, interactive state, and the PDF viewer. Use the existing `@/` alias for shared UI primitives and utilities.
- Keep authenticated requests in [tutor-api.ts](apps/web/app/tutor-api.ts). Use TanStack Query for server state, including learner and resource identity in query keys. Forward query cancellation signals, invalidate affected records after writes, and clear private cache data when the session ends.
- Keep draft input and presentation state local. Reset the study session when the active source or tutor language changes. Reuse existing error, loading, and empty-state patterns.
- Use the semantic Tailwind tokens in [globals.css](apps/web/app/globals.css) and the shadcn/ui primitives under [components/ui](apps/web/components/ui/). Follow the [design system](DESIGN%20SYSTEM.md) when adding controls or changing interaction states.
- Follow the existing [ESLint](apps/web/eslint.config.mjs) and [TypeScript](apps/web/tsconfig.json) configurations. Root lint, test, and build commands are listed in [Testing](TESTING.md).
