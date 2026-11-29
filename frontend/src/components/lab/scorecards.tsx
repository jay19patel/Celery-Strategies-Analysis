"use client";

import Link from "next/link";
import { ChevronRight } from "lucide-react";
import { Area, AreaChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { R, TOOLTIP_STYLE, VERDICT } from "@/components/lab/shared";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { dateTime, num, pnlClass, signed, signedPct, usd } from "@/lib/format";
import type { LabStrategy } from "@/lib/types";
import { cn } from "@/lib/utils";

/** Its account's equity trade by trade: the shape says more than the total — steady, lucky, or bleeding. */
function Curve({ s }: { s: LabStrategy }) {
  if (s.curve.length < 2) return <div className="grid h-16 place-items-center text-[11px] text-muted-foreground">curve after 2 closed trades</div>;
  const data = [{ t: s.curve[0][0] - 1, v: s.start }, ...s.curve.map(([t, v]) => ({ t, v }))];
  const tone = s.pnl >= 0 ? "var(--profit)" : "var(--loss)";
  return (
    <ResponsiveContainer width="100%" height={64}>
      <AreaChart data={data} margin={{ top: 4, right: 2, bottom: 0, left: 2 }}>
        <XAxis dataKey="t" type="number" domain={["dataMin", "dataMax"]} hide />
        <YAxis hide domain={["dataMin", "dataMax"]} />
        <ReferenceLine y={s.start} stroke="var(--chart-ref)" strokeDasharray="2 3" />
        <Tooltip
          contentStyle={TOOLTIP_STYLE}
          labelFormatter={(t) => dateTime(Number(t))}
          formatter={(v) => [usd(Number(v)), "Account"]}
        />
        <Area type="linear" dataKey="v" stroke={tone} strokeWidth={2} fill={tone} fillOpacity={0.1} dot={false} animationDuration={450} />
      </AreaChart>
    </ResponsiveContainer>
  );
}

/** How many of its trades the account also took, and what each side made. */
function Split({ s }: { s: LabStrategy }) {
  const total = s.taken + s.skipped;
  const took = total ? (100 * s.taken) / total : 0;
  return (
    <div className="space-y-1.5">
      <div className="flex h-2 gap-0.5 overflow-hidden rounded-full bg-secondary">
        {s.taken > 0 && <div className="rounded-full bg-primary" style={{ width: `${took}%` }} />}
        {s.skipped > 0 && <div className="flex-1 rounded-full bg-muted-foreground/50" />}
      </div>
      <div className="flex justify-between text-[11px] text-muted-foreground">
        <span><span className="mr-1 inline-block size-2 rounded-full bg-primary" />account took {s.taken} · <R v={s.taken_r} digits={1} /></span>
        <span><span className="mr-1 inline-block size-2 rounded-full bg-muted-foreground/50" />only lab {s.skipped} · <R v={s.skipped_r} digits={1} /></span>
      </div>
    </div>
  );
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <div className="text-[11px] text-muted-foreground">{label}</div>
      <div className="num text-sm font-medium">{children}</div>
    </div>
  );
}

export function Scorecards({ strategies, label }: { strategies: LabStrategy[]; label: (name: string) => string }) {
  return (
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
      {strategies.map((s) => {
        const verdict = VERDICT[s.verdict];
        return (
          <Link key={s.strategy} href={`/lab/${encodeURIComponent(s.strategy)}`} className="group block rounded-xl outline-none focus-visible:ring-2 focus-visible:ring-primary/50">
          <Card className="h-full transition-colors group-hover:border-primary/40">
            <CardContent className="space-y-3 py-4">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="truncate font-semibold">{label(s.strategy)}</div>
                  <div className="text-[11px] text-muted-foreground">{s.family === "perp" ? "perpetual" : "options"} · {s.trades} closed{s.open ? ` · ${s.open} open` : ""}</div>
                </div>
                <Badge variant={verdict.tone}>{verdict.text}</Badge>
              </div>
              <div className="flex items-baseline gap-2">
                <span className="num text-2xl font-semibold">{usd(s.equity)}</span>
                <span className={cn("num text-sm", pnlClass(s.pnl))}>{signed(s.pnl)} · {signedPct(s.return_pct)}</span>
                <R v={s.total_r} className="ml-auto text-xs" />
              </div>
              <Curve s={s} />
              <div className="grid grid-cols-4 gap-2">
                <Fact label="Win rate">{s.win_rate === null ? "—" : `${num(s.win_rate, 0)}%`}</Fact>
                <Fact label="Avg trade"><R v={s.avg_r} /></Fact>
                <Fact label="Profit factor">{s.profit_factor === null ? "—" : num(s.profit_factor, 2)}</Fact>
                <Fact label="Worst dip"><span className={s.max_drawdown_pct ? "text-loss" : undefined}>{s.max_drawdown_pct ? `-${num(s.max_drawdown_pct, 1)}%` : "—"}</span></Fact>
              </div>
              <Split s={s} />
              <div className="flex items-center justify-end gap-0.5 text-[11.5px] font-medium text-primary">
                All {s.trades + s.open} trades <ChevronRight className="size-3.5 transition-transform group-hover:translate-x-0.5" />
              </div>
            </CardContent>
          </Card>
          </Link>
        );
      })}
    </div>
  );
}
