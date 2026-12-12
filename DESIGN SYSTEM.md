# GroundTutor AI design system

The study desk uses a pale paper background, light cards, and forest-green actions. The library and selected material remain visible side by side on larger screens. On narrower screens, they stack with the library first.

## Foundations

| Role | Token or pattern |
| --- | --- |
| Page and reading text | `background` #f3f5ef and `foreground` #182b24 |
| Cards and borders | `card` #fdfefa, `border` #dce3d8, `input` #ccd7cc |
| Primary action | `primary` #225641 with white text |
| Supporting surfaces and text | `secondary` #eaf0e8, `muted` #edf1e9, `muted-foreground` #526157, `accent` #e7eee5 |
| Focus and errors | `ring` #4e8069 and `destructive` #9c3028 |
| Typography | Georgia with serif fallbacks for entry and workspace headings. Tailwind's sans-serif stack for controls and reading text. |
| Spacing and shape | Workspace uses a `max-w-6xl` container with responsive padding. Corner radius tokens range from 0.4rem to 0.9rem. |

[globals.css](apps/web/app/globals.css) defines the tokens and responsive layouts. Use semantic utilities such as `bg-card` and `text-muted-foreground`. Reuse the existing [shadcn/ui primitives](apps/web/components/ui/) for buttons, fields, alerts, cards, and badges.

## Study interface

- **Library** shows the source type, title, and preparation status. Mark the selected item and keep long titles readable. The import form shows only the fields relevant to the selected source type, including handwritten photos.
- **Scan review** pairs each page image with its recognized text, uncertain spans marked like quoted passages, and an editable correction field. Confirm, skip, and retry are explicit buttons with loading, success, and error states. Preparation continues only after every page is decided.
- **Voice answers** sit beside the answer field as a record control with elapsed time, transcribing, retry, and cancel states. Transcripts land in the existing textarea for editing; if typed text changed mid-recording, a visible choice keeps one version. Unsupported browsers and blocked microphones get plain fallback text instead of a broken control.
- **Study panel** offers Practice and Ask the source after preparation. Practice displays the server-confirmed topic difficulty badge (`Easy`, `Medium`, `Hard`) and the active question's saved difficulty badge, updating topic difficulty only after the server confirms a graded attempt. When opened from **Due reviews**, a scheduled-review banner explains the `>= 60` advance / `< 60` reset / ungradable rules and offers a **Return to ordinary practice** action; graded completion replaces the banner with the confirmed next local due date and cadence step (`1-day` / `3-day` / `7-day`), while ungradable answers keep the review due and retryable. Use visible form labels and clear primary actions, guard against duplicate concurrent uploads/submissions, preserve unsent typed answers across failed `503`/`5xx` attempts, show empty-topic and `session_expired` recovery prompts (with **Start new session**), and recover from `review_stale`/`review_not_due` errors. Keep pending, failed, needs-review, ready, and empty states distinguishable through text rather than color alone.
- **Due reviews** appears in workspace navigation with a live due count badge, lists actionable items with `Overdue` vs `Due today` local-calendar labels, local formatted due times, difficulty and cadence badges, and an accessible **Start review** action that focuses the opened study heading. Future non-due rows appear in a read-only upcoming section without an action button. Loading, empty, error/retry, and pagination states match the Mastery pattern.
- **Feedback** pairs a score or “Ungraded” with readable feedback and original source evidence. For outside-source questions, use the existing refusal alert.
- **Evidence** uses a page or paragraph label on each citation button. Opening evidence focuses `#source-location`; `Escape` or closing restores focus to the opening element. Paragraphs highlight the exact quoted span. PDFs display the cited physical page alongside the quote, and PDF canvas elements scale within narrow (`320 px`) viewports.
- **Language** switches generated prompts, feedback, and answers between English and Hindi. Set the language attribute on generated learner-facing text. Preserve the quote's original wording. The surrounding workspace labels currently use English.
- **Mastery** shows weak topics first. The chart shows low scores by numbered topic and the matching list gives the exact counts, topic difficulty badge, source title, error/retry state, and practice action. Use the “Needs practice” badge alongside the chart.
- **Delete material** opens an alert dialog naming the source and affected study history. The dialog focuses Cancel initially, uses the destructive button variant, and restores focus to the library heading or `#material-kind` after deletion.

## Interaction checks

- Provide a keyboard-reachable `.skip-link` to `#main-content` ([page.tsx](apps/web/app/page.tsx)), an app icon ([icon.svg](apps/web/app/icon.svg)), visible focus rings, labeled form fields, `@media (prefers-reduced-motion: reduce)` handling, and status or alert semantics for asynchronous changes.
- Check layout on desktop (`1440 px`) and narrow mobile widths (`320 px`, `390 px`, `768 px`). Wrap long source text and titles, stack metadata cleanly with `>= 36–44 px` touch targets, fit PDFs to their container, and keep action and citation controls reachable with zero horizontal overflow.
- Check pending, retry, no-topic, ungraded, refusal, review, expired-session, and loaded evidence states. Use the [browser checklist](TESTING.md#browser-and-release-checks) when changing the study flow.
