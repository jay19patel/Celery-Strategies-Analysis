"use client";

import { Bar, BarChart, Cell, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { rText, TOOLTIP_STYLE } from "@/components/lab/shared";
import { num, signed, signedPct } from "@/lib/format";
import type { LabStrategy } from "@/lib/types";

/** Every strategy's profit on its own account over all its signals, best first: green made money, red lost it. */
export function Leaderboard({ strategies, label }: { strategies: LabStrategy[]; label: (name: string) => string }) {
  const data = [...strategies].sort((a, b) => b.pnl - a.pnl).map((s) => ({ ...s, name: label(s.strategy) }));
  return (
    <ResponsiveContainer width="100%" height={Math.max(160, data.length * 34 + 24)}>
      <BarChart data={data} layout="vertical" margin={{ top: 4, right: 56, bottom: 4, left: 0 }} barCategoryGap={8}>
        <XAxis type="number" tickFormatter={(v) => signed(Number(v), 0)} tick={{ fontSize: 11, fill: "var(--chart-text)" }} tickLine={false} axisLine={false} />
        <YAxis type="category" dataKey="name" width={120} tick={{ fontSize: 12, fill: "var(--foreground)" }} tickLine={false} axisLine={false} />
        <ReferenceLine x={0} stroke="var(--chart-ref)" />
        <Tooltip
          cursor={{ fill: "var(--chart-grid)" }}
          contentStyle={TOOLTIP_STYLE}
          formatter={(_v, _n, item) => {
            const s = item.payload as LabStrategy;
            return [`${signed(s.pnl)} (${signedPct(s.return_pct)}) · ${rText(s.total_r)} · ${s.trades} trades · ${s.win_rate === null ? "—" : `${num(s.win_rate, 0)}%`} won · avg ${rText(s.avg_r)}`, "Total"];
          }}
        />
        <Bar dataKey="pnl" radius={4} barSize={18} label={{ position: "right", fontSize: 11, fill: "var(--chart-text)", formatter: (v: unknown) => signed(Number(v), 0) }}>
          {data.map((s) => (
            <Cell key={s.strategy} fill={s.pnl >= 0 ? "var(--profit)" : "var(--loss)"} />
          ))}
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}
