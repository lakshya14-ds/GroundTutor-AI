"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

import ErrorNotice from "./error-notice";
import type { Difficulty, Review, TutorApi } from "./tutor-api";

const pageSize = 8;
const difficulties = { easy: "Easy", medium: "Medium", hard: "Hard" } satisfies Record<Difficulty, string>;

function formatLocalDateTime(iso: string): string {
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function isOverdue(dueAt: string): boolean {
  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  return new Date(dueAt).getTime() < startOfToday.getTime();
}

export default function DueReviews({
  api,
  learnerId,
  summaryData,
  summaryPending = false,
  summaryError = null,
  onRetrySummary,
  onReconnect,
  onStartReview,
  onReturnToStudy,
}: {
  api: TutorApi;
  learnerId: string;
  summaryData?: Review[];
  summaryPending?: boolean;
  summaryError?: Error | null;
  onRetrySummary?: () => void;
  onReconnect?: () => void;
  onStartReview: (review: Review) => void;
  onReturnToStudy: () => void;
}) {
  const [page, setPage] = useState(0);
  const needsPagedDue = page > 0 || (summaryData !== undefined && summaryData.length > 50);
  const pagedDueReviews = useQuery({
    queryKey: ["learner", learnerId, "reviews", "due", "page", page],
    queryFn: ({ signal }) =>
      api.get<Review[]>(`/reviews?due_only=true&limit=${pageSize + 1}&offset=${page * pageSize}`, signal),
    enabled: needsPagedDue || !summaryData,
    staleTime: 10_000,
  });

  const allFromSummary = summaryData && summaryData.length <= 50 ? summaryData : undefined;
  const dueFromSummary = allFromSummary?.filter((row) => row.is_due);
  const dueSource = needsPagedDue ? pagedDueReviews.data : dueFromSummary ?? pagedDueReviews.data;

  const isPending = needsPagedDue ? pagedDueReviews.isPending : (summaryData ? false : summaryPending && pagedDueReviews.isPending);
  const activeError = needsPagedDue ? pagedDueReviews.error : summaryError ?? pagedDueReviews.error;
  const hasSuccess = needsPagedDue ? pagedDueReviews.isSuccess : !!dueSource;

  const dueRows = dueSource?.slice(0, pageSize) ?? [];
  const hasMoreDue = (dueSource?.length ?? 0) > pageSize;
  const upcomingRows = (allFromSummary ?? []).filter((row) => !row.is_due);

  return (
    <Card className="animate-enter">
      <CardHeader className="flex flex-col items-start justify-between gap-3 sm:flex-row">
        <div className="min-w-0">
          <CardTitle role="heading" aria-level={2}>Due reviews</CardTitle>
          <CardDescription>
            Weak topics schedule spaced checks at 1, 3, then 7 days. Scores of 60 or higher advance;
            scores below 60 reset to 1 day. Ungraded answers do not change the schedule.
          </CardDescription>
        </div>
        <Button variant="outline" size="sm" className="min-h-9 shrink-0" onClick={onReturnToStudy}>
          Return to ordinary practice
        </Button>
      </CardHeader>
      <CardContent className="flex flex-col gap-5">
        {isPending && <p role="status">Loading due reviews…</p>}
        <ErrorNotice error={activeError} onReconnect={onReconnect} />
        {activeError && (
          <Button
            variant="outline"
            className="min-h-9 self-start"
            onClick={() => {
              if (!needsPagedDue && onRetrySummary) onRetrySummary();
              else void pagedDueReviews.refetch();
            }}
          >
            Reload reviews
          </Button>
        )}
        {hasSuccess && !activeError && dueRows.length === 0 && (
          <p className="text-sm text-muted-foreground">
            {page ? "There are no due reviews on this page." : "No reviews are due right now."}
          </p>
        )}
        {dueRows.length > 0 && (
          <ol className="grid gap-2">
            {dueRows.map((row) => {
              const overdue = isOverdue(row.due_at);
              return (
                <li
                  key={row.topic_id}
                  className="flex flex-col items-start justify-between gap-3 rounded-lg border px-3 py-3 sm:flex-row sm:items-center"
                >
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium wrap-anywhere">{row.topic_title}</span>
                      <Badge variant="default" className="border-transparent bg-accent text-accent-foreground">
                        {overdue ? "Overdue" : "Due today"}
                      </Badge>
                      <Badge variant="outline">{difficulties[row.difficulty]}</Badge>
                      <Badge variant="outline">{row.interval_days}-day step</Badge>
                    </div>
                    <p className="text-sm text-muted-foreground wrap-anywhere">{row.document_title}</p>
                    <p className="text-xs text-muted-foreground">Due {formatLocalDateTime(row.due_at)}</p>
                  </div>
                  <Button
                    size="sm"
                    className="min-h-9 shrink-0"
                    aria-label={`Start review: ${row.topic_title}`}
                    onClick={() => onStartReview(row)}
                  >
                    Start review
                  </Button>
                </li>
              );
            })}
          </ol>
        )}
        {(page > 0 || hasMoreDue) && (
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" className="min-h-9" disabled={page === 0} onClick={() => setPage(page - 1)}>
              Previous reviews
            </Button>
            <Button
              size="sm"
              variant="outline"
              className="min-h-9"
              disabled={!hasMoreDue}
              onClick={() => setPage(page + 1)}
            >
              Next reviews
            </Button>
          </div>
        )}
        {upcomingRows.length > 0 && (
          <section className="flex flex-col gap-2 border-t pt-4" aria-label="Upcoming scheduled reviews">
            <h3 className="text-sm font-medium">Upcoming scheduled reviews</h3>
            <p className="text-xs text-muted-foreground">
              Future reviews open here when they become due.
            </p>
            <ul className="grid gap-2">
              {upcomingRows.map((row) => (
                <li
                  key={row.topic_id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-lg border bg-muted/20 px-3 py-2.5"
                >
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-medium wrap-anywhere">{row.topic_title}</span>
                      <Badge variant="outline">Upcoming</Badge>
                      <Badge variant="outline">{difficulties[row.difficulty]}</Badge>
                      <Badge variant="outline">{row.interval_days}-day step</Badge>
                    </div>
                    <p className="text-xs text-muted-foreground wrap-anywhere">{row.document_title}</p>
                    <p className="text-xs text-muted-foreground">Scheduled for {formatLocalDateTime(row.due_at)}</p>
                  </div>
                </li>
              ))}
            </ul>
          </section>
        )}
      </CardContent>
    </Card>
  );
}
