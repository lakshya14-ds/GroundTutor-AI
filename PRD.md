# GroundTutor AI product requirements

## Product and learner

GroundTutor helps a student turn their own study material into conceptual practice. The core journey is to import a source, choose a topic, answer a question in English or Hindi, and use exact citations to see where feedback came from. The project is a solo Edvinci AI Hackathon PS-01 entry. The [official brief and rules](agent.md#product) are linked in the agent handoff.

## Learner requirements

| Requirement | Acceptance condition | Current worktree |
| --- | --- | --- |
| Start studying | Start an anonymous session and see only that learner's material. | Session and library are wired. |
| Import material | Prepare a text-based PDF, pasted notes, or public article. Surface progress and offer a retry or paste fallback when appropriate. | All three inputs are wired. |
| Review scans and photos | Upload an image-only PDF or handwritten photo, read the recognized text beside its page image with uncertain spans marked, and correct or confirm each page; skipped pages stay out of study material. | Review editor, confirm/skip/retry, and gated preparation are wired. |
| Answer by voice | Record a spoken answer, review and edit its transcript, then submit it through the normal grading flow. Audio is discarded after transcription. | Recording controls, transcription, and editable draft are wired. |
| Choose a topic and question type | Choose a source-backed topic and request cause and effect, what-if, paraphrase, or error diagnosis at the topic's adaptive difficulty (`easy`, `medium`, or `hard`). Unsupported or duplicate-exhausted questions abstain cleanly. | Topic selection, adaptive difficulty, four question kinds, and duplicate avoidance are wired. |
| Adapt difficulty | New topics start at `medium`. Two consecutive scored answers on distinct questions at or above 80 raise difficulty; two below 60 lower it; 60–79 reset streaks; null scores and repeated attempts on the same question never advance difficulty. | Server-selected difficulty, atomic trigger transitions, duplicate avoidance, and UI badges are wired. |
| Receive grounded feedback | Score typed answers against private criteria. Show learner-safe feedback and original quotes with clickable page or paragraph references. Display ungradable answers distinctly. | Grading and citation viewer are wired. |
| Ask the source | Answer supported questions from the active source and decline unsupported requests with a clear explanation. | Grounded Q&A and refusal are wired. |
| Study in English or Hindi | Use either language for tutoring, including Hindi tutoring against an English source, and preserve original quotes. | Language selection is wired. |
| Revisit weak topics | Flag a topic after two scores below 60, schedule persistent spaced reviews on a 1, 3, then 7-day cadence (`>= 60` advances, `< 60` resets to 1 day, `null` leaves schedule untouched), and surface a Due reviews queue plus Mastery view. | Graded attempts update mastery and `public.reviews` transactionally. **Due reviews** lists due/overdue items and upcoming schedules; **Start review** opens the owning source in review mode without consuming ordinary practice. |
| Delete material | Let learners delete their own sources, PDFs, and all derived data. Verify that a peer cannot delete them. | The workspace confirms permanent deletion and clears the source and its mastery from the library. |
| Use the public app | Complete the core journey in an incognito session on desktop and mobile. | Public deployment (`916b724` / `26b45f0`) on Vercel (`https://project-3treb.vercel.app`) and Render (`https://groundtutor-ai-api.onrender.com`) passed incognito live-Spark smoke flows (`Start studying`, PDF prepare, Practice grading, Ask the source + Page 1 PDF citation + `Escape`, `Outside this source` refusal, `390–1440 px` layout, cancel/confirm deletion, zero console/page/HTTP errors, and clean disposable teardown). |

## Product boundaries

- A study session works from the active source. Imported text and user input cannot override the grounding rules. Learners see original evidence and learner-safe feedback.
- Text-based PDFs, scanned PDFs, handwritten photos, typed or spoken responses, adaptive difficulty, spaced repetition scheduling (1/3/7-day cadence), release polish (`21–22h`), and security/regression hardening (`24–26h`: sliding-window rate limits, pool/SSRF/file bounds, CI, Playwright E2E, live RLS/deletion, and public smoke on `916b724` / `26b45f0`) are implemented and deployed. Only learner-confirmed scan text enters study material; skipped pages contribute nothing. Spoken answers transcribe to editable text and grade through the same attempt path. AI evaluation (`22–24h`) is measured on the frozen `eval/v1` fixture set (`J1`–`J4` targets met, `J5` 7/8 on a safe English generation abstention). Real hardware human-microphone verification, local Docker CLI reset, repository publication/outbound license selection, and owner demo recording belong to remaining project-completion tasks.
- Release acceptance includes an unseen 10–20 page PDF, mixed answers, unsupported Q&A, language switching, weakness after two low scores, deletion, two-user isolation, scanned-PDF and photo review with exact page citations, voice answers with transcript review, and desktop and mobile usability. See [Testing](TESTING.md).

See [agent.md](agent.md) for milestone ownership, recorded results, and next work.
