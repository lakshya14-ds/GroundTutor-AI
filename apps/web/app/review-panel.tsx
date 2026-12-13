"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { CardContent } from "@/components/ui/card";
import { Field, FieldLabel } from "@/components/ui/field";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";

import ErrorNotice from "./error-notice";
import type { ReviewPage, ReviewSpan, ReviewState, StudyDocument, TutorApi } from "./tutor-api";

const pageStates = {
  needs_review: "Needs review",
  confirmed: "Confirmed",
  skipped: "Skipped",
  failed: "Recognition failed",
} satisfies Record<ReviewPage["status"], string>;

function MarkedDraft({ text, spans }: { text: string; spans: ReviewSpan[] }) {
  if (!text) return <p className="text-sm text-muted-foreground">No text was recognized on this page.</p>;
  const ordered = spans
    .filter((span) => span.start >= 0 && span.end <= text.length && span.start < span.end)
    .toSorted((first, second) => first.start - second.start || first.end - second.end);
  const parts: React.ReactNode[] = [];
  let cursor = 0;
  for (const [index, span] of ordered.entries()) {
    if (span.start < cursor) continue;
    parts.push(<span key={`plain-${index}`}>{text.slice(cursor, span.start)}</span>);
    parts.push(<mark key={`mark-${index}`}>{text.slice(span.start, span.end)}</mark>);
    cursor = span.end;
  }
  parts.push(<span key="tail">{text.slice(cursor)}</span>);
  return <p className="readable-text">{parts}</p>;
}

function PageImage({ api, learnerId, documentId, title, page, onReconnect }: {
  api: TutorApi; learnerId: string; documentId: string; title: string; page: number; onReconnect?: () => void;
}) {
  const image = useQuery({
    queryKey: ["learner", learnerId, "review-image", documentId, page],
    queryFn: ({ signal }) => api.reviewImage(documentId, page, signal),
    staleTime: Infinity,
  });
  const [url, setUrl] = useState<string>();
  useEffect(() => {
    if (!image.data) return;
    const objectUrl = URL.createObjectURL(image.data);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- object URL lifecycle keyed by blob identity
    setUrl(objectUrl);
    return () => URL.revokeObjectURL(objectUrl);
  }, [image.data]);
  if (image.isPending) return <p role="status">Loading page image…</p>;
  if (image.isError || !url) return (
    <div className="flex flex-col items-start gap-2">
      <ErrorNotice error={image.error} onReconnect={onReconnect} />
      <Button variant="outline" size="sm" onClick={() => image.refetch()}>Reload image</Button>
    </div>
  );
  return (
    // eslint-disable-next-line @next/next/no-img-element
    <img src={url} alt={`Scanned page ${page} of ${title}`}
      className="w-full rounded-2xl border border-border bg-white shadow-xs" />
  );
}

function ReviewPageCard({ api, learnerId, document, page, onReconnect }: {
  api: TutorApi; learnerId: string; document: StudyDocument; page: ReviewPage; onReconnect?: () => void;
}) {
  const queries = useQueryClient();
  const reviewKey = ["learner", learnerId, "review", document.id];
  const [text, setText] = useState(page.confirmed_text ?? page.draft_text);
  const decide = useMutation({
    mutationFn: (action: "confirm" | "skip") =>
      api.post<ReviewPage>(
        `/documents/${document.id}/review/${page.page_number}/${action}`,
        action === "confirm" ? { text: text.trim() } : undefined,
      ),
    onSuccess: (updated) => {
      queries.setQueryData<ReviewState>(reviewKey, (state) => state && {
        ...state, pages: state.pages.map((item) => item.page_number === updated.page_number ? updated : item),
      });
      setText(updated.confirmed_text ?? updated.draft_text);
    },
    onSettled: () => { void queries.invalidateQueries({ queryKey: reviewKey }); },
  });
  const retry = useMutation({
    mutationFn: () => api.post<ReviewPage>(`/documents/${document.id}/review/${page.page_number}/retry`),
    onSuccess: (updated) => {
      queries.setQueryData<ReviewState>(reviewKey, (state) => state && {
        ...state, pages: state.pages.map((item) => item.page_number === updated.page_number ? updated : item),
      });
      setText(updated.confirmed_text ?? updated.draft_text);
    },
    onSettled: () => { void queries.invalidateQueries({ queryKey: reviewKey }); },
  });
  const busy = decide.isPending || retry.isPending;
  const badgeTone =
    page.status === "confirmed"
      ? "border-transparent bg-surface-mint text-positive"
      : page.status === "failed"
        ? "border-transparent bg-surface-orchid text-orchid-ink"
        : page.status === "needs_review"
          ? "border-transparent bg-surface-apricot text-warning-ink"
          : "";
  return (
    <article aria-labelledby={`review-page-${page.page_number}`} className="animate-enter flex flex-col gap-4 rounded-2xl border border-border bg-deep/55 p-4 sm:p-5">
      <div className="flex flex-wrap items-center gap-2">
        <h3 id={`review-page-${page.page_number}`} className="font-display text-base font-semibold text-foreground">Page {page.page_number}</h3>
        <Badge variant="outline" className={badgeTone}>{pageStates[page.status]}</Badge>
      </div>
      <div className="review-grid">
        <PageImage api={api} learnerId={learnerId} documentId={document.id} title={document.title} page={page.page_number} onReconnect={onReconnect} />
        <div className="flex min-w-0 flex-col gap-3">
          <section aria-label={`Recognized text for page ${page.page_number}`} className="rounded-xl border border-border bg-white p-3.5">
            <h4 className="mb-1.5 text-sm font-semibold text-foreground">Recognized text</h4>
            <MarkedDraft text={page.draft_text} spans={page.uncertain_spans} />
            {page.uncertain_spans.length > 0 && page.status === "needs_review" && (
              <p className="mt-1.5 text-xs text-muted-foreground">Highlighted words are uncertain. Check them against the image.</p>
            )}
            {page.status === "failed" && (
              <Alert variant="destructive" className="mt-2"><AlertTitle>Recognition failed</AlertTitle>
                <AlertDescription>Retry recognition, or type the page yourself and confirm.</AlertDescription></Alert>
            )}
          </section>
          <Field>
            <FieldLabel htmlFor={`review-text-${page.page_number}`}>Corrected text</FieldLabel>
            <Textarea id={`review-text-${page.page_number}`} rows={6} maxLength={8000}
              value={text} onChange={(event) => setText(event.target.value)} disabled={busy} />
          </Field>
          <div className="flex flex-wrap gap-2">
            <Button className="min-h-9" disabled={busy || !text.trim()} onClick={() => decide.mutate("confirm")}>
              {decide.isPending ? "Confirming…" : page.status === "confirmed" ? "Confirm again" : "Confirm text"}
            </Button>
            <Button className="min-h-9" variant="outline" disabled={busy} onClick={() => decide.mutate("skip")}>Skip page</Button>
            {(page.status === "failed" || page.status === "needs_review") && (
              <Button className="min-h-9" variant="outline" disabled={busy} onClick={() => retry.mutate()}>
                {retry.isPending ? "Retrying…" : "Retry recognition"}
              </Button>
            )}
          </div>
          {(decide.isPending || retry.isPending) && <p role="status">Saving your review…</p>}
          <ErrorNotice error={decide.error ?? retry.error} onReconnect={onReconnect} />
          {page.status === "confirmed" && <p role="status" className="text-sm text-positive">Confirmed. Only this text enters your study material.</p>}
          {page.status === "skipped" && <p role="status" className="text-sm text-muted-foreground">Skipped. This page contributes no text.</p>}
        </div>
      </div>
    </article>
  );
}

export default function ReviewPanel({ api, learnerId, document, onContinue, continuing, continueError, onReconnect }: {
  api: TutorApi;
  learnerId: string;
  document: StudyDocument;
  onContinue: () => void;
  continuing: boolean;
  continueError: Error | null;
  onReconnect?: () => void;
}) {
  const review = useQuery({
    queryKey: ["learner", learnerId, "review", document.id],
    queryFn: ({ signal }) => api.get<ReviewState>(`/documents/${document.id}/review`, signal),
  });
  const pages = review.data?.pages ?? [];
  const unresolved = pages.filter((page) => page.status === "needs_review" || page.status === "failed");
  return (
    <CardContent className="flex flex-col gap-4">
      <p className="text-sm text-muted-foreground">
        Some pages need your eyes before they can join your study material. Check each page against its image,
        correct the text, then confirm it. Skipped pages stay out of topics, questions, and answers.
      </p>
      {review.isPending && <p role="status">Loading pages to review…</p>}
      <ErrorNotice error={review.error} onReconnect={onReconnect} />
      {review.isError && <Button variant="outline" className="self-start" onClick={() => review.refetch()}>Reload review</Button>}
      {review.isSuccess && pages.length === 0 && (
        <p role="status">Nothing is waiting for review. Continue preparation to finish.</p>
      )}
      <div className={cn("flex flex-col gap-4")}>
        {pages.map((page) => (
          <ReviewPageCard key={`${page.page_number}:${page.status}`} api={api} learnerId={learnerId}
            document={document} page={page} onReconnect={onReconnect} />
        ))}
      </div>
      {review.isSuccess && (
        <div className="flex flex-wrap items-center gap-3">
          <Button disabled={continuing || unresolved.length > 0} onClick={onContinue}>
            {continuing ? "Preparing…" : unresolved.length > 0
              ? `Confirm or skip ${unresolved.length} remaining page${unresolved.length === 1 ? "" : "s"}`
              : "Continue preparation"}
          </Button>
          <ErrorNotice error={continueError} onReconnect={onReconnect} />
        </div>
      )}
    </CardContent>
  );
}
