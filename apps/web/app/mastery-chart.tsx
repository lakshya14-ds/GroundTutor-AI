"use client";

import { useId } from "react";
import { Bar, BarChart, CartesianGrid, Cell, LabelList, ReferenceLine, ResponsiveContainer, XAxis, YAxis } from "recharts";
import type { Mastery } from "./tutor-api";

type TrackProps = { x?: number; y?: number; width?: number; height?: number };

function CapsuleTrack({ x = 0, y = 0, width = 0, height = 0, patternId }: TrackProps & { patternId: string }) {
  if (width <= 0 || height <= 0) return null;
  const radius = Math.min(12, Math.floor(width / 2), Math.floor(height / 2));
  return (
    <rect
      x={x}
      y={y}
      width={width}
      height={height}
      rx={radius}
      ry={radius}
      fill={`url(#${patternId})`}
    />
  );
}

export default function MasteryChart({ rows }: { rows: Mastery[] }) {
  const patternId = useId().replace(/:/g, "");
  const data = rows.map((row, index) => ({ topic: String(index + 1), lowScores: row.low_score_count }));
  return (
    <div aria-hidden="true" className="w-full min-w-0 overflow-hidden rounded-2xl border border-[#DFDBF8] bg-deep/75 p-4">
      <p className="mb-3 text-sm font-medium text-foreground">Scores below 60 by topic</p>
      <ResponsiveContainer width="100%" height={188} initialDimension={{ width: 240, height: 188 }}>
        <BarChart data={data} margin={{ top: 18, right: 8, left: 0, bottom: 0 }} accessibilityLayer={false}>
          <defs>
            <pattern id={patternId} width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
              <rect width="8" height="8" fill="#EAE7FA" />
              <line x1="0" y1="0" x2="0" y2="8" stroke="#D7D2F5" strokeWidth="3" />
            </pattern>
          </defs>
          <CartesianGrid vertical={false} stroke="var(--color-border)" strokeDasharray="3 3" />
          <XAxis dataKey="topic" tickLine={false} axisLine={false} tick={{ fill: "var(--color-muted-foreground)", fontSize: 12 }} />
          <YAxis allowDecimals={false} width={28} domain={[0, (max: number) => Math.max(max + 1, 3)]} tickLine={false} axisLine={false} tick={{ fill: "var(--color-muted-foreground)", fontSize: 12 }} />
          <ReferenceLine y={2} stroke="#D97706" strokeDasharray="4 3" />
          <Bar
            dataKey="lowScores"
            radius={[12, 12, 12, 12]}
            maxBarSize={42}
            background={(props: TrackProps) => <CapsuleTrack {...props} patternId={patternId} />}
            isAnimationActive={false}
          >
            {data.map((entry) => (
              <Cell
                key={entry.topic}
                fill={
                  entry.lowScores >= 2
                    ? "#FDBA74"
                    : entry.lowScores === 1
                      ? "#A6B0FA"
                      : "#AEE2CC"
                }
              />
            ))}
            <LabelList dataKey="lowScores" position="top" fill="#14131A" fontSize={11} fontWeight={600} />
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
