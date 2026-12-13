# GroundTutor AI design system

The study workspace is bright, airy, and scholarly: a cool-lavender canvas, pure white reading sheets, periwinkle surfaces for learning moments, crisp near-black ink, and selective mint, apricot, sky-blue, and rose accents that carry progress and state without cluttering navigation. Direction: `bright, crisp, encouraging` (world: lavender notebook sheets, stacked study books, and clean desk paper). The system was shaped with the `unslop` skill (Damir Sokolovsky, CC BY 4.0) and Anthropic's `frontend-design` skill; see the iteration record in [agent.md](agent.md) for how each shaped it.

## Foundations

| Role | Token or pattern |
| --- | --- |
| Page canvas and primary ink | `background` `#f6f6fb`, `card` `#ffffff`, `foreground` `#14131a` |
| Tinted wells and borders | `deep` `#efeffd` (question studio, evidence snippets, empty states), `raised` `#f4f3fc`, `border` `#e3e1f2` hairlines, `input` `#cbc7e4` |
| Primary action | `primary` `#14131a` pill fill with `#ffffff` ink |
| Brand & active learning accents | `surface-periwinkle` `#c4ccfa`, `surface-lavender` `#e4e0fb`, `accent` `#4338ca` (high-contrast indigo ink and active citation chips) |
| Pastel state surfaces | `surface-mint` `#d7efe5` with `positive` `#136f44` (`Ready`, scores `>= 60`); `surface-apricot` `#ffe5bf` with `warning-ink` `#823c00` (`Needs practice`, `Due today`, scores `< 60`); `surface-orchid` `#fce1ee` with `orchid-ink` `#8f1d53` (`Overdue`, `Needs attention`); `surface-sky` `#dbeafe` with `sky-ink` `#1e40af` (PDF & step badges) |
| Supporting text | `muted-foreground` `#525066`; `secondary` `#e8e5fb` fill with `#26233d` ink |
| Error controls | `destructive` `#c43235` fill with `#ffffff` ink; `danger` `#d94e52` hairlines with `surface-orchid` alert tint |
| Source quotes & scan spans | `mark` `#ffe08a` with `#14131a` ink for verbatim highlight spans |
| Focus | 2px `ring` `#4338ca` outline, 3px offset on programmatic skip/heading targets |
| Typography | Plus Jakarta Sans (bundled variable, `Plus Jakarta Sans Variable`: display headings and wordmark, weight 600), Instrument Sans (bundled variable, `Instrument Sans Variable`: UI and reading text, weights 400–500), system mono stack with `tabular-nums` for scores, locators, counts, and timers |
| Spacing and shape | 4px grid; page `max-w-6xl`; pill buttons (`rounded-full`); cards (`16px`–`28px`), inputs/selects (`12px` `rounded-lg`) with nested-radius proportions |

[globals.css](apps/web/app/globals.css) defines the light color tokens (`color-scheme: light`) and responsive layouts. Use semantic utilities (`bg-card`, `bg-surface-lavender`, `text-muted-foreground`) and reuse the [shadcn/ui primitives](apps/web/components/ui/) and 1.5px vector [icons](apps/web/components/ui/icons.tsx). Original brand artwork lives in [icon.svg](apps/web/app/icon.svg) and [books-brand.tsx](apps/web/components/ui/books-brand.tsx) using stacked books rather than a letter monogram.

## Study interface

- **Landing** pairs an editorial white card (`BooksMark`, `Study from your own material`, subhead, and black pill `Start studying` CTA) beside a pastel periwinkle canvas hosting the stacked-books/open-notebook illustration and a code-built study preview card (`92 / 100` mint pill and `Page 3 ↗` locator), followed by a 3-column pastel numbered strip (`01 Add your material`, `02 Answer real questions`, `03 Open the evidence`).
- **Library** displays source cards with pastel kind icons (`PDF` sky, `Pasted notes` lavender, `Web page` mint) and crisp `Ready` mint badges. The active card highlights in soft lavender (`bg-surface-lavender/65`). The import form shows only fields required for the chosen type, including handwritten photos.
- **Study workspace** provides pill tabs (`Study desk`, `Due reviews` with due badge, `Mastery`) above the library and active document sheet. Inside a document, `Practice` and `Ask the source` switch cleanly between topic/type/difficulty controls (inside a tinted `#efeffd` question well) and source Q&A, preserving due-review status banners, scheduled cadence rules, and reload/retry actions.
- **Feedback and evidence signature** pairs a tabular monospace score pill (mint `>= 60`, apricot `< 60`, quiet neutral `Ungraded`) with readable explanation and clickable `Page N ↗` / `Paragraph N ↗` indigo locator chips inside `Original source evidence`. Opening a citation moves keyboard focus to `#source-location`, displays either the rendered PDF white page or the passage with `<mark>` yellow quote highlights, and restores focus to the opener on `Escape` or close.
- **Mastery and due reviews** pair two real-count pastel summary cards (`Weak on page` in apricot and `Graded answers` in mint) with a diagonally hatched capsule-track Recharts chart (`Scores below 60 by topic`) and ranked practice actions. `Due reviews` distinguishes `Overdue` (orchid), `Due today` (apricot), and read-only `Upcoming` items with local-timezone dates and `Start review`.
- **Scan review** places each white-framed scanned page image next to its extracted draft (apricot `<mark>` uncertain spans), editable text box, and `Confirm text` / `Skip page` / `Retry recognition` actions.
- **Voice answers and deletion** provide an inline `Record answer` control with a pulsing `.live-dot` indicator and timer during active recording, editable transcript collision choice, blocked-microphone/unsupported fallbacks, and a motion-settled `Delete material` confirmation dialog that focuses `Cancel` initially and restores library focus after deletion.
- **Language** switches prompts, feedback, and answers between English and Hindi (`lang="hi"`). Devanagari text always uses the sans stack with `Nirmala UI` / `Noto Sans Devanagari` fallbacks and relaxed `1.8`–`1.85` line height, while preserving verbatim original-language source quotations.
- **Motion** uses one curve (`cubic-bezier(0.22, 1, 0.36, 1)`), 120–180 ms feedback, 160–220 ms dialogs, 300 ms entrances with at most 50 ms step stagger; transform/opacity only, active press scale `0.98`, named transitions only (`never transition-all`). Only the live recording indicator loops.

## Interaction checks

- Provide a keyboard-reachable `.skip-link` to `#main-content` ([page.tsx](apps/web/app/page.tsx)), the stacked-books [icon.svg](apps/web/app/icon.svg), visible 2px indigo focus rings (including unlayered ID-specific rings on `#main-content`, `#study-document-heading`, `#library-heading`, `#source-location`), labeled form controls, `@media (prefers-reduced-motion: reduce)` animation collapse, and `status` / `alert` live regions.
- Verify responsive layout at `1440 px`, `768 px`, `390 px`, and `320 px` with `>= 36–44 px` touch targets on mobile controls, responsive Recharts/PDF scaling, and zero horizontal overflow. Use the [browser checklist](TESTING.md#browser-and-release-checks) when changing study flows.
