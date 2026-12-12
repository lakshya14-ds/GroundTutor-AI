# GroundTutor AI product requirements

## Product and learner

GroundTutor helps a student turn their own study material into conceptual practice. The core journey is to import a source, choose a topic, answer a question in English or Hindi, and use exact citations to see where feedback came from. The project is a solo Edvinci AI Hackathon PS-01 entry. The [official brief and rules](agent.md#product) are linked in the agent handoff.

## Learner requirements

| Requirement | Acceptance condition | Current worktree |
| --- | --- | --- |
| Start studying | Start an anonymous session and see only that learner's material. | Session and library are wired. |
| Import material | Prepare a text-based PDF, pasted notes, or public article. Surface progress and offer a retry or paste fallback when appropriate. | All three inputs are wired. |
| Choose a topic and question type | Choose a source-backed topic and request cause and effect, what-if, paraphrase, or error diagnosis. Unsupported questions abstain cleanly. | Topic selection and four question kinds are wired. |
| Receive grounded feedback | Score typed answers against private criteria. Show learner-safe feedback and original quotes with clickable page or paragraph references. Display ungradable answers distinctly. | Grading and citation viewer are wired. |
| Ask the source | Answer supported questions from the active source and decline unsupported requests with a clear explanation. | Grounded Q&A and refusal are wired. |
| Study in English or Hindi | Use either language for tutoring, including Hindi tutoring against an English source, and preserve original quotes. | Language selection is wired. |
| Revisit weak topics | Flag a topic after two scores below 60, exclude null scores from mastery, and offer targeted practice and a mastery view. | Graded attempts update mastery transactionally. The dashboard and topic selector prioritize weak topics. |
| Delete material | Let learners delete their own sources, PDFs, and all derived data. Verify that a peer cannot delete them. | The workspace confirms permanent deletion and clears the source and its mastery from the library. |
| Use the public app | Complete the core journey in an incognito session on desktop and mobile. | Local browser milestone recorded. Public end-to-end verification is pending. |

## Product boundaries

- A study session works from the active source. Imported text and user input cannot override the grounding rules. Learners see original evidence and learner-safe feedback.
- Text-based PDFs and typed responses are the current baseline. OCR for scanned PDFs, voice, and further adaptive features are later milestones. The transcription route currently returns HTTP 501 after authorization.
- Release acceptance includes an unseen 10–20 page PDF, mixed answers, unsupported Q&A, language switching, weakness after two low scores, deletion, two-user isolation, and desktop and mobile usability. See [Testing](TESTING.md).

See [agent.md](agent.md) for milestone ownership, recorded results, and next work.
