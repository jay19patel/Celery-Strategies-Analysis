"use client";

import { Bar, BarChart, Cell, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { rText, TOOLTIP_STYLE } from "@/components/lab/shared";
import { num, signed } from "@/lib/format";
import type { LabStrategy } from "@/lib/types";

/** Every strategy's total R on all its signals, best first: green made money, red lost it. */
export function Leaderboard({ strategies, label }: { strategies: LabStrategy[]; label: (name: string) => string }) {
  const data = [...strategies].sort((a, b) => b.total_r - a.total_r).map((s) => ({ ...s, name: label(s.strategy) }));
  return (
    <ResponsiveContainer width="100%" height={Math.max(160, data.length * 34 + 24)}>
      <BarChart data={data} layout="vertical" margin={{ top: 4, right: 56, bottom: 4, left: 0 }} barCategoryGap={8}>
        <XAxis type="number" tickFormatter={(v) => rText(Number(v), 0)} tick={{ fontSize: 11, fill: "var(--chart-text)" }} tickLine={false} axisLine={false} />
        <YAxis type="category" dataKey="name" width={150} tick={{ fontSize: 12, fill: "var(--foreground)" }} tickLine={false} axisLine={false} />
        <ReferenceLine x={0} stroke="var(--chart-ref)" />
        <Tooltip
          cursor={{ fill: "var(--chart-grid)" }}
          contentStyle={TOOLTIP_STYLE}
          formatter={(_v, _n, item) => {
            const s = item.payload as LabStrategy;
            return [`${rText(s.total_r)} · ${signed(s.pnl)} · ${s.trades} trades · ${s.win_rate === null ? "—" : `${num(s.win_rate, 0)}%`} won · avg ${rText(s.avg_r)}`, "Total"];
          }}
        />
        <Bar dataKey="total_r" radius={4} barSize={18} label={{ position: "right", fontSize: 11, fill: "var(--chart-text)", formatter: (v: unknown) => rText(Number(v), 1) }}>
          {data.map((s) => (
            <Cell key={s.strategy} fill={s.total_r >= 0 ? "var(--profit)" : "var(--loss)"} />
          ))}
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}
