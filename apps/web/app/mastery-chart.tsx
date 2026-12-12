"use client";

import { Bar, BarChart, CartesianGrid, ReferenceLine, ResponsiveContainer, XAxis, YAxis } from "recharts";
import type { Mastery } from "./tutor-api";

export default function MasteryChart({ rows }: { rows: Mastery[] }) {
  const data = rows.map((row, index) => ({ topic: String(index + 1), lowScores: row.low_score_count }));
  return (
    <div aria-hidden="true">
      <p className="mb-2 text-sm text-muted-foreground">Scores below 60 by topic</p>
      <ResponsiveContainer width="100%" height={176} initialDimension={{ width: 300, height: 176 }}>
        <BarChart data={data} margin={{ top: 6, right: 8, left: 0, bottom: 0 }} accessibilityLayer={false}>
          <CartesianGrid vertical={false} stroke="var(--color-border)" />
          <XAxis dataKey="topic" tickLine={false} axisLine={false} />
          <YAxis allowDecimals={false} width={30} domain={[0, (max: number) => Math.max(max, 2)]} />
          <ReferenceLine y={2} stroke="var(--color-destructive)" strokeDasharray="4 3" />
          <Bar dataKey="lowScores" fill="var(--color-primary)" radius={[4, 4, 0, 0]} isAnimationActive={false} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
