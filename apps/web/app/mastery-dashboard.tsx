"use client";

import { useQuery } from "@tanstack/react-query";
import dynamic from "next/dynamic";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { IconChart, IconCheckCircle, IconTarget } from "@/components/ui/icons";
import { cn } from "@/lib/utils";

import ErrorNotice from "./error-notice";
import type { Difficulty, Mastery, TutorApi } from "./tutor-api";

const MasteryChart = dynamic(() => import("./mastery-chart"), { ssr: false });
const pageSize = 8;
const difficulties = { easy: "Easy", medium: "Medium", hard: "Hard" } satisfies Record<Difficulty, string>;

export default function MasteryDashboard({ api, learnerId, onPractice, onReconnect }: {
  api: TutorApi;
  learnerId: string;
  onPractice: (topic: Mastery) => void;
  onReconnect?: () => void;
}) {
  const [page, setPage] = useState(0);
  const mastery = useQuery({
    queryKey: ["learner", learnerId, "mastery", "page", page],
    queryFn: ({ signal }) => api.get<Mastery[]>(`/mastery?limit=${pageSize + 1}&offset=${page * pageSize}`, signal),
    staleTime: 10_000,
  });
  const rows = mastery.data?.slice(0, pageSize) ?? [];
  const weakCount = rows.filter((row) => row.is_weak).length;
  const gradedTotal = rows.reduce((sum, row) => sum + row.graded_attempt_count, 0);

  return (
    <Card className="animate-enter">
      <CardHeader>
        <CardTitle role="heading" aria-level={2}>Mastery</CardTitle>
        <CardDescription>Topics move up for practice after two scores below 60. Only scored answers count.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-5">
        {mastery.isPending && <p role="status">Loading mastery…</p>}
        <ErrorNotice error={mastery.error} onReconnect={onReconnect} />
        {mastery.isError && <Button variant="outline" className="min-h-9 self-start" onClick={() => mastery.refetch()}>Reload mastery</Button>}
        {mastery.isSuccess && rows.length === 0 && (
          <div className="flex flex-col items-start gap-2 rounded-2xl border border-dashed border-input bg-deep/55 p-5">
            <span className="grid size-10 place-items-center rounded-xl bg-surface-lavender text-accent" aria-hidden="true">
              <IconChart className="size-5" />
            </span>
            <p className="text-sm font-medium text-foreground">
              {page ? "There are no topics on this page." : "Complete a graded answer to see your topics here."}
            </p>
            <p className="text-xs text-muted-foreground">
              Each graded practice answer updates topic difficulty and tracks scores below 60.
            </p>
          </div>
        )}
        {rows.length > 0 && <>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="flex items-center justify-between gap-3 rounded-2xl bg-surface-apricot px-4 py-3.5 text-warning-ink">
              <div className="min-w-0">
                <p className="text-xs font-medium">Weak on page</p>
                <p className="font-mono text-2xl font-semibold tabular-nums text-foreground">{weakCount}</p>
              </div>
              <span className="grid size-9 shrink-0 place-items-center rounded-full bg-white/75 text-warning-ink" aria-hidden="true">
                <IconTarget />
              </span>
            </div>
            <div className="flex items-center justify-between gap-3 rounded-2xl bg-surface-mint px-4 py-3.5 text-positive">
              <div className="min-w-0">
                <p className="text-xs font-medium">Graded answers</p>
                <p className="font-mono text-2xl font-semibold tabular-nums text-foreground">{gradedTotal}</p>
              </div>
              <span className="grid size-9 shrink-0 place-items-center rounded-full bg-white/75 text-positive" aria-hidden="true">
                <IconCheckCircle />
              </span>
            </div>
          </div>
          <MasteryChart rows={rows} />
          <ol className="grid gap-2.5">
            {rows.map((row, index) => (
              <li key={row.topic_id} className="flex flex-col items-start justify-between gap-3 rounded-2xl border border-border bg-deep/45 px-4 py-3.5 sm:flex-row sm:items-center">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span
                      className={cn(
                        "font-mono grid size-6 shrink-0 place-items-center rounded-full text-xs font-semibold tabular-nums",
                        row.is_weak ? "bg-surface-apricot text-warning-ink" : "bg-surface-lavender text-accent",
                      )}
                      aria-hidden="true"
                    >
                      {index + 1}
                    </span>
                    <span className="font-semibold wrap-anywhere text-foreground">{row.topic_title}</span>
                    <Badge variant="outline">{difficulties[row.difficulty]}</Badge>
                    {row.is_weak && (
                      <Badge variant="default" className="border-transparent bg-surface-apricot text-warning-ink">
                        Needs practice
                      </Badge>
                    )}
                  </div>
                  <p className="mt-1 text-sm text-muted-foreground wrap-anywhere">{row.document_title}</p>
                  <p className="font-mono text-xs text-muted-foreground tabular-nums">{row.low_score_count} of {row.graded_attempt_count} below 60</p>
                </div>
                <Button size="sm" className="min-h-9 shrink-0" variant={row.is_weak ? "default" : "outline"}
                  aria-label={`Practice ${row.topic_title}`} onClick={() => onPractice(row)}>Practice topic</Button>
              </li>
            ))}
          </ol>
        </>}
        {(page > 0 || (mastery.data?.length ?? 0) > pageSize) && <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" className="min-h-9" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous topics</Button>
          <Button size="sm" variant="outline" className="min-h-9" disabled={(mastery.data?.length ?? 0) <= pageSize} onClick={() => setPage(page + 1)}>Next topics</Button>
        </div>}
      </CardContent>
    </Card>
  );
}
