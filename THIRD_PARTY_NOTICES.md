# Third-Party Notices and Attribution

## Repository Outbound License Status

**Pending project owner decision.** No `LICENSE` file has been added to this repository yet, and both workspace manifests (`package.json` and `apps/web/package.json`) are marked `"private": true`. Until the project owner (`lakshya14-ds`) selects and publishes an outbound license, no implicit license grant is made beyond repository inspection and verification.

---

## Original Assets and Sample Material

- **App Icon & Hero Artwork** ([apps/web/app/icon.svg](apps/web/app/icon.svg), [books-brand.tsx](apps/web/components/ui/books-brand.tsx)): Original SVG assets authored for GroundTutor AI (stacked study books emblem and open-notebook illustration). No external stock assets or character illustrations.
- **Frozen Evaluation & Sample PDF Fixture** ([downloadable PDF](samples/groundtutor-sample-kelp.pdf), [generator](apps/api/eval/v1/pages.py), [cases.json](apps/api/eval/v1/cases.json), [manifest.json](apps/api/eval/v1/manifest.json)): Synthetic 12-page kelp-farming field notes authored specifically for GroundTutor AI (`build_eval_pdf`, `sha256: d3ff2ac57e59009b24a784bceae24be30a718c4925903ea03ea999df8ba34cb3`). All facts are fictional with zero external copyright or dataset license obligations.
- **Ingestion Fixture Data** ([apps/api/scripts/check_ingestion.py](apps/api/scripts/check_ingestion.py)): Synthetic PDF/notes/HTML strings authored for offline pipeline verification.

---

## Pretrained Models, Tokenizers & External Model Services

| Component | Source / Revision | License / Terms | Usage in GroundTutor AI |
| --- | --- | --- | --- |
| `intfloat/multilingual-e5-small` (`model.onnx`, `tokenizer.json`, `tokenizer_config.json`, `config.json`) | Hugging Face revision `614241f622f53c4eeff9890bdc4f31cfecc418b3` | **MIT License** | Local CPU ONNX Runtime passage/query embeddings (default FP32 `470 MB` weights) and E5 tokenization (`500`-token windows, git-ignored under `apps/api/.onnx/`). |
| `Xenova/multilingual-e5-small` (`model_quantized.onnx`) | Hugging Face revision `761b726dd34fb83930e26aab4e9ac3899aa1fa78` | **MIT License** (derived from `intfloat/multilingual-e5-small`) | Provisioned during API Docker builds (`E5_ONNX_QUANTIZED=1`, `118 MB`) to fit Render Free memory bounds. |
| Meta Muse Spark (`muse-spark-1.3`) | Meta Model API (`https://api.meta.ai/v1/chat/completions`) | Proprietary external API service; governed by the key holder's Meta Platform/Developer terms | Topic extraction, question generation & verification, rubric grading & verification, source Q&A & refusal, and multimodal OCR page transcription. Not redistributed in this repo. |
| Meta Voice Transcribe (`muse-voice-transcribe-1.0`) | Meta Voice API (`https://api.meta.ai/v1/asr/transcribe`) | Proprietary external API service; governed by the key holder's Meta Platform/Developer terms | Single-turn stateless WAV speech-to-text transcription. Not redistributed in this repo. |

---

## Direct Backend Dependencies (`apps/api/pyproject.toml`)

Verified from package metadata in `apps/api/.venv`:

| Package | Version Verified | License | Notes |
| --- | --- | --- | --- |
| `fastapi` | `0.167.0` | MIT | Web API framework |
| `httpx` | `0.29.0` | BSD-3-Clause | HTTP client / keep-alive Supabase pool & safe fetcher |
| `onnxruntime` | `1.32.0` | MIT | Local CPU inference for E5 embeddings |
| `pillow` | `11.3.0` | MIT-CMU | Bounded image validation & PDF normalization |
| `psycopg[binary]` | `3.3.10` | **LGPL-3.0-only** | PostgreSQL driver (`binary` extras bundle libpq/deps under upstream binary notices) |
| `pydantic` | `2.14.4` | MIT | Schema validation & typed API contracts |
| `pypdf` | `6.21.4` | BSD-3-Clause | Physical-page text PDF parsing & decompression limits |
| `pypdfium2` | `4.30.0` | **(Apache-2.0 OR BSD-3-Clause) AND `LicenseRef-PdfiumThirdParty`** | PDF page rasterization; bundles PDFium binaries and PDFium third-party notices |
| `python-dotenv` | `1.2.4` | BSD-3-Clause | `.env` loading |
| `tokenizers` | `0.23.3` | Apache-2.0 | Fast Hugging Face E5 tokenizer |
| `trafilatura` | `2.4.0` | Apache-2.0 | Deterministic HTML article extraction |
| `uvicorn` | `0.56.0` | BSD-3-Clause | ASGI server |
| `playwright` *(dev)* | `1.66.0` | Apache-2.0 | Browser E2E regression & public smoke automation |
| `pytest` *(dev)* | `9.2.0` | MIT | Offline test runner |
| `ruff` *(dev)* | `0.17.7` | MIT | Python linter |

---

## Direct Frontend & Workspace Dependencies (`package.json`, `apps/web/package.json`)

Verified from `node_modules/*/package.json`:

| Package | Version Verified | License |
| --- | --- | --- |
| `@supabase/supabase-js` | `2.120.0` | MIT |
| `@tanstack/react-query` | `5.108.7` | MIT |
| `class-variance-authority` | `0.7.1` | Apache-2.0 |
| `clsx` | `2.1.1` | MIT |
| `@fontsource-variable/plus-jakarta-sans`, `@fontsource-variable/instrument-sans` | `5.3.1` / `5.3.1` | OFL-1.1 (bundled display + interface variable fonts, no build-time fetch) |
| `next` | `16.5.1` | MIT |
| `radix-ui` | `1.8.4` | MIT |
| `react`, `react-dom` | `19.3.1` | MIT |
| `react-pdf` | `11.1.0` | MIT (bundles `pdfjs-dist` under Apache-2.0) |
| `recharts` | `3.11.3` | MIT |
| `tailwind-merge` | `3.7.3` | MIT |
| `@tailwindcss/postcss`, `tailwindcss` *(dev)* | `4.3.5` | MIT |
| `@types/node`, `@types/react`, `@types/react-dom` *(dev)* | `24.19.5` / `19.3.3` / `19.3.0` | MIT |
| `eslint`, `eslint-config-next` *(dev)* | `9.39.5` / `16.5.1` | MIT |
| `postcss` *(dev)* | `8.5.34` | MIT |
| `typescript` *(dev)* | `5.9.3` | Apache-2.0 |
| UI primitives (`apps/web/components/ui/`) | — | MIT-style [shadcn/ui](https://ui.shadcn.com/) component patterns styled with project semantic tokens |
