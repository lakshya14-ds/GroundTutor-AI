# GroundTutor AI

GroundTutor turns a learner's PDFs, pasted notes, or web pages into conceptual practice with source citations. The planned tutor grades typed answers, identifies weak topics for review, and works in English and Hindi. This repository currently contains the first-hour scaffold. See the official [Edvinci PS-01 brief](https://www.edvinci.com/hackathons/edvinci-ai-hackathon-2026/problems/1) and the [agent handoff](agent.md).

## Run locally

Use Node.js 20.9 or newer, npm, Python 3.12+, and uv. Run these commands from the repository root. In PowerShell, use `npm.cmd` if your execution policy blocks `npm.ps1`.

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

```powershell
npm run lint
npm test
npm run build
```

`npm test` runs web type checking and the API's Pytest suite. The API tests use fixtures and require no credentials.

## Live smoke checks

Set `META_API_KEY` and `DATABASE_URL` in the ignored root `.env`. Use an API key from [Meta Model API](https://dev.meta.ai/platform). In Supabase, open **Connect** and choose **Session pooler** for IPv4 compatibility. Copy that PostgreSQL URI to `DATABASE_URL`, replace the password placeholder and percent-encode special characters in the password.

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
uv run --directory apps/api python -m app.smoke spark
uv run --directory apps/api python -m app.smoke db
```

The Spark command makes one authenticated request to `POST https://api.meta.ai/v1/chat/completions` using `muse-spark-1.3` by default. It requests structured output, parses the assistant content in `choices[0].message.content`, checks that the response finished normally, and validates the JSON against a local schema. The DB command makes a PostgreSQL connection over TLS and runs `SELECT 1`. Both commands report failures without printing keys or connection strings. [Meta structured output](https://dev.meta.ai/docs/structured-output) · [Supabase connection options](https://supabase.com/docs/guides/database/connecting-to-postgres)

## Hosting setup

- **Supabase** creates the PostgreSQL project. Auth, migrations, private storage and RLS are the next milestone.
- **Vercel** uses the Next.js framework and project root `apps/web`. Keep the npm lockfile at the monorepo root. The [GroundTutor project](https://vercel.com/lakshyarora14-4128s-projects/groundtutor-ai/settings/build-and-deployment) is configured for a later deployment.
- **Render** is the selected API host. The [GroundTutor project](https://dashboard.render.com/project/prj-dce246e1egvs738v906g) has a Production environment. When deploying from Git, create a Docker Web Service with root `apps/api`, Dockerfile path `./Dockerfile`, Docker build context `.`, and health check path `/health`. The container binds to `PORT`. Put backend secrets in the Render service environment.

## First-hour verification

- The Next.js production build, web and API lint, TypeScript checking and three API tests passed locally. The production web homepage and the running Uvicorn `/health` route both returned HTTP 200.
- On December 11, 2026, the local Spark smoke command called `muse-spark-1.3` over the authenticated Meta API, received HTTP 200 and validated the JSON response against its schema.
- The local DB smoke command connected to the project's Supabase Session pooler over TLS and received `1` from PostgreSQL `SELECT 1`.
- Vercel was provisioned with the Next.js preset and the `apps/web` root. A Render project is ready for the API. Docker and hosted deployment need their own verification.

## AI assistance

The scaffolding and initial smoke scripts were written with Codex. The tutor will use Meta Muse Spark to generate questions and feedback from learner-provided evidence once the retrieval and tutor milestones are implemented.
