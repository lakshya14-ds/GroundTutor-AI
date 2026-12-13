"use client";

import { useQuery } from "@tanstack/react-query";
import dynamic from "next/dynamic";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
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
  return (
    <Card className="animate-enter">
      <CardHeader>
        <CardTitle role="heading" aria-level={2}>Mastery</CardTitle>
        <CardDescription>Topics move up for practice after two scores below 60. Only scored answers count.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {mastery.isPending && <p role="status">Loading mastery…</p>}
        <ErrorNotice error={mastery.error} onReconnect={onReconnect} />
        {mastery.isError && <Button variant="outline" className="min-h-9 self-start" onClick={() => mastery.refetch()}>Reload mastery</Button>}
        {mastery.isSuccess && rows.length === 0 &&
          <p className="text-sm text-muted-foreground">{page ? "There are no topics on this page." : "Complete a graded answer to see your topics here."}</p>}
        {rows.length > 0 && <>
          <MasteryChart rows={rows} />
          <ol className="grid gap-2">
            {rows.map((row, index) => (
              <li key={row.topic_id} className="flex flex-col items-start justify-between gap-3 rounded-lg border px-3 py-3 sm:flex-row sm:items-center">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-sm text-muted-foreground tabular-nums" aria-hidden="true">{index + 1}</span>
                    <span className="font-medium wrap-anywhere">{row.topic_title}</span>
                    <Badge variant="outline">{difficulties[row.difficulty]}</Badge>
                    {row.is_weak && <Badge variant="default" className="border-transparent bg-accent text-accent-foreground">Needs practice</Badge>}
                  </div>
                  <p className="text-sm text-muted-foreground wrap-anywhere">{row.document_title}</p>
                  <p className="text-xs text-muted-foreground">{row.low_score_count} of {row.graded_attempt_count} below 60</p>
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
