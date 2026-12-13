# GroundTutor AI design system

The study desk is a lamp-lit night room: near-black warm charcoal surfaces, paper-white text, a serif display voice, and one amber accent that marks selection, the score that matters, and due work. Chrome stays quiet so evidence, scores, and the source itself carry the color. Direction: `lamp-lit, exact, steady` (world: the night study desk). The system was set with the `unslop` skill (Damir Sokolovsky, CC BY 4.0) and Anthropic's `frontend-design` skill; see the iteration report in [agent.md](agent.md) for how each shaped it.

## Foundations

| Role | Token or pattern |
| --- | --- |
| Page and reading text | `background` #14120f and `foreground` #ece7d9 |
| Surfaces and borders | `deep` #0d0c0a (question area, evidence wells), `card` #1b1915, `raised` #24211c (inputs, active rows), `border` #2b2822 hairlines, `input` #3a352c |
| Primary action | `primary` #ece7d9 off-white fill with #191612 text |
| Accent (rare) | `accent` #e2a63b with #191612 text: selection, key score figure, due/weak badges, citation locators |
| Supporting text | `muted-foreground` #a79e8e secondary; `secondary` #24211c fill with #cfc7b4 text |
| Meaning | `positive` #5fc98e for Ready/completed; `destructive` #c5402f fill with white text; `danger` #e57373 hairlines for error alerts (text stays light) |
| Source quotes | `mark` #e9b558 with #171310 text for exact-quote highlights |
| Focus | 2px `ring` #e8b45a outline, 3px on skip-target headings |
| Typography | Fraunces (bundled variable, display only: brand, landing hero, desk/document/source headings), Instrument Sans (interface, bundled variable, weights 400–500, 600 rare), system mono stack with tabular figures for scores, locators, counts, timers |
| Spacing and shape | 4px grid; page `max-w-6xl`; corner radii 6/8/12/16 by element size with nested-radius math; sidebar rows 32–36 |

[globals.css](apps/web/app/globals.css) defines the tokens and responsive layouts. Use semantic utilities such as `bg-card` and `text-muted-foreground`. Reuse the existing [shadcn/ui primitives](apps/web/components/ui/) for buttons, fields, alerts, cards, and badges. The theme is unconditionally dark (`color-scheme: dark`); do not add `dark:` variants or light-theme branches.

## Study interface

- **Landing** is an asymmetric split: copy (brand tile, headline, subhead, one primary action) beside a code-built study-card preview showing a real question, answer excerpt, amber score, and `Page 3 ↗` locator, followed by a three-step strip (Add your material, Answer real questions, Open the evidence). No generated imagery, no decoration.
- **Library** lists sources with title, kind, and status on stacked lines (never dot-joined); the active source takes the raised surface and hairline; `Ready` renders in positive green. The import form shows only the fields relevant to the selected source type, including handwritten photos.
- **Study panel** offers Practice and Ask the source after preparation. The mode switch uses primary/outline buttons; practice controls keep topic, question type, and generation. When opened from **Due reviews**, a scheduled-review banner explains the `>= 60` advance / `< 60` reset / ungradable rules and offers a **Return to ordinary practice** action; graded completion replaces the banner with the confirmed next local due date and cadence step (`1-day` / `3-day` / `7-day`), while ungradable answers keep the review due and retryable. Keep pending, failed, needs-review, ready, and empty states distinguishable through text rather than color alone.
- **Feedback** pairs an amber mono score figure (or quiet “Ungraded”) with readable feedback and the evidence signature below. For outside-source questions, use the existing refusal alert.
- **Evidence signature** (used consistently, only this product would have it): every citation opens with a mono `Page N ↗` / `Paragraph N ↗` locator chip in amber on a raised hairline chip; quoted spans highlight in amber mark with dark text. Opening evidence focuses `#source-location`; `Escape` or closing restores focus to the opening element. Paragraphs highlight the exact quoted span. PDFs render the cited physical page as a white sheet inside the dark viewer, and PDF canvas elements scale within narrow (`320 px`) viewports.
- **Due reviews** appears in workspace navigation with a live due count badge, lists actionable items with `Overdue` vs `Due today` amber badges plus local-calendar labels, local formatted due times, difficulty and cadence badges, and an accessible **Start review** action that focuses the opened study heading. Future non-due rows appear in a read-only upcoming section without an action button. Loading, empty, error/retry, and pagination states match the Mastery pattern.
- **Mastery** shows weak topics first with amber `Needs practice` badges. One chart leads: neutral bars with the accent only on topics at/above the weak threshold (2 low scores), muted grid and mono tick labels, dashed threshold line. The matching list gives exact counts, difficulty badge, source title, error/retry state, and practice action.
- **Scan review** pairs each page image (white sheet) with its recognized text, uncertain spans marked in amber, and an editable correction field. Confirm, skip, and retry are explicit buttons with loading, success, and error states. Preparation continues only after every page is decided.
- **Voice answers** sit beside the answer field as a record control with a pulsing live dot and mono elapsed timer while recording, plus transcribing, retry, and cancel states. Transcripts land in the existing textarea for editing; if typed text changed mid-recording, a visible choice keeps one version. Unsupported browsers and blocked microphones get plain fallback text instead of a broken control.
- **Language** switches generated prompts, feedback, and answers between English and Hindi. Set the language attribute on generated learner-facing text. Preserve the quote's original wording. Serif display is Latin-only; Hindi always renders in the interface sans with Devanagari system fallbacks and relaxed line-height. The surrounding workspace labels currently use English.
- **Delete material** opens a motion-settled alert dialog naming the source and affected study history over a dimmed backdrop. The dialog focuses Cancel initially, uses the destructive button variant, and restores focus to the library heading or `#material-kind` after deletion.
- **Motion** uses one curve (`cubic-bezier(0.22, 1, 0.36, 1)`), 120–180 ms feedback, 160–220 ms dialogs, 300–500 ms entrances with at most a 6-item 50 ms stagger; transform/opacity only, press scale 0.98, named transitions (never `transition-all`, no loops, no springs, no layout-property animation). Result reveals (feedback, evidence, source viewer, view cards, dialogs) fade and rise 8 px once; the recording dot is the only loop, allowed because it signals live capture.

## Interaction checks

- Provide a keyboard-reachable `.skip-link` to `#main-content` ([page.tsx](apps/web/app/page.tsx)), an app icon ([icon.svg](apps/web/app/icon.svg)), visible 2px amber focus rings (including skip-target headings), labeled form fields, `@media (prefers-reduced-motion: reduce)` handling that collapses all animation, and status or alert semantics for asynchronous changes.
- Check layout on desktop (`1440 px`) and narrow mobile widths (`320 px`, `390 px`, `768 px`). Wrap long source text and titles, stack metadata cleanly with `>= 36–44 px` touch targets, fit PDFs to their container, and keep action and citation controls reachable with zero horizontal overflow.
- Check pending, retry, no-topic, ungraded, refusal, review, expired-session, and loaded evidence states. Use the [browser checklist](TESTING.md#browser-and-release-checks) when changing the study flow.
