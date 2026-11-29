"use client";

// One lab strategy on its own paper account: its equity, the days it made and lost money on, where
// and how its trades ended, and every signal it gave — each one opens like a position on the account.

import { useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { ArrowLeft } from "lucide-react";
import { Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { LabTradeDetail } from "@/components/lab/trade-detail";
import { R, TOOLTIP_STYLE, VERDICT } from "@/components/lab/shared";
import { StrategyTrades } from "@/components/lab/strategy-trades";
import { PageHeader } from "@/components/shared/page";
import { Empty, LoadError, Loading } from "@/components/shared/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { dateTime, num, pnlClass, signed, signedPct, usd } from "@/lib/format";
import { useApi } from "@/lib/live";
import type { LabCut, LabDetail, LabTradeFull, StrategiesResponse } from "@/lib/types";
import { cn } from "@/lib/utils";

function Stat({ label, children, hint }: { label: string; children: React.ReactNode; hint?: string }) {
  return (
    <Card>
      <CardContent className="space-y-1 py-3">
        <p className="text-xs text-muted-foreground">{label}</p>
        <div className="num text-2xl font-semibold">{children}</div>
        {hint && <p className="text-[11.5px] text-muted-foreground">{hint}</p>}
      </CardContent>
    </Card>
  );
}

const shortDay = (t: number) => new Date(t * 1000).toLocaleDateString("en-GB", { day: "2-digit", month: "short" });

/** Its account over time: the starting balance as the baseline, each closed trade a step. */
function Equity({ d }: { d: LabDetail }) {
  const curve = d.record?.curve ?? [];
  if (curve.length < 2) return <Empty title="The curve starts after 2 closed trades" />;
  const data = [{ t: curve[0][0] - 1, v: d.start }, ...curve.map(([t, v]) => ({ t, v }))];
  const tone = (d.record?.pnl ?? 0) >= 0 ? "var(--profit)" : "var(--loss)";
  return (
    <ResponsiveContainer width="100%" height={240}>
      <AreaChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="var(--chart-grid)" vertical={false} />
        <XAxis dataKey="t" type="number" domain={["dataMin", "dataMax"]} tickFormatter={(t) => shortDay(Number(t))} tick={{ fontSize: 11, fill: "var(--chart-text)" }} tickLine={false} axisLine={false} />
        <YAxis domain={["auto", "auto"]} width={56} tickFormatter={(v) => usd(Number(v), 0)} tick={{ fontSize: 11, fill: "var(--chart-text)" }} tickLine={false} axisLine={false} />
        <ReferenceLine y={d.start} stroke="var(--chart-ref)" strokeDasharray="3 3" />
        <Tooltip contentStyle={TOOLTIP_STYLE} labelFormatter={(t) => dateTime(Number(t))} formatter={(v) => [usd(Number(v)), "Account"]} />
        <Area type="linear" dataKey="v" stroke={tone} strokeWidth={2} fill={tone} fillOpacity={0.1} dot={false} animationDuration={450} />
      </AreaChart>
    </ResponsiveContainer>
  );
}

function Daily({ d }: { d: LabDetail }) {
  if (!d.daily.length) return <Empty title="No closed trades yet" />;
  return (
    <ResponsiveContainer width="100%" height={200}>
      <BarChart data={d.daily} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="var(--chart-grid)" vertical={false} />
        <XAxis dataKey="day" tickFormatter={(v) => String(v).slice(5)} tick={{ fontSize: 11, fill: "var(--chart-text)" }} tickLine={false} axisLine={false} />
        <YAxis width={48} tickFormatter={(v) => signed(Number(v), 0)} tick={{ fontSize: 11, fill: "var(--chart-text)" }} tickLine={false} axisLine={false} />
        <ReferenceLine y={0} stroke="var(--chart-ref)" />
        <Tooltip
          cursor={{ fill: "var(--chart-grid)" }}
          contentStyle={TOOLTIP_STYLE}
          formatter={(_v, _n, item) => {
            const c = item.payload as LabCut & { day: string };
            return [`${signed(c.pnl)} · ${c.trades} trade${c.trades === 1 ? "" : "s"} · ${c.wins} won`, c.day];
          }}
        />
        <Bar dataKey="pnl" radius={3}>
          {d.daily.map((c) => <Cell key={c.day} fill={c.pnl >= 0 ? "var(--profit)" : "var(--loss)"} />)}
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}

function CutTable({ title, head, rows }: { title: string; head: string; rows: (LabCut & { name: string })[] }) {
  return (
    <Card>
      <CardHeader><CardTitle>{title}</CardTitle></CardHeader>
      <CardContent className="px-0 pb-2">
        {!rows.length ? (
          <Empty title="Nothing closed yet" />
        ) : (
          <table className="w-full text-[12.5px] [&_td]:px-4 [&_td]:py-1.5 [&_th]:px-4 [&_th]:py-1.5 [&_th]:text-left [&_th]:font-medium [&_th]:text-muted-foreground">
            <thead><tr><th>{head}</th><th className="text-right">Trades</th><th className="text-right">Won</th><th className="text-right">P&L</th><th className="text-right">R</th></tr></thead>
            <tbody>
              {rows.map((c) => (
                <tr key={c.name} className="border-t">
                  <td className="font-medium capitalize">{c.name}</td>
                  <td className="num text-right">{c.trades}</td>
                  <td className="num text-right text-muted-foreground">{num((100 * c.wins) / c.trades, 0)}%</td>
                  <td className={cn("num text-right", pnlClass(c.pnl))}>{signed(c.pnl)}</td>
                  <td className="text-right"><R v={c.r} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </CardContent>
    </Card>
  );
}

export default function LabStrategyPage() {
  const name = decodeURIComponent(useParams<{ strategy: string }>().strategy);
  const [days, setDays] = useState("30");
  const [open, setOpen] = useState<LabTradeFull | null>(null);
  const { data, error, isLoading } = useApi<LabDetail>(`/lab/${encodeURIComponent(name)}?days=${days}`, { refreshInterval: 30_000 });
  const { data: info } = useApi<StrategiesResponse>("/strategies");
  const label = (n: string) => info?.strategies.find((s) => s.name === n)?.label ?? n;
  const rec = data?.record;
  const verdict = rec ? VERDICT[rec.verdict] : null;

  return (
    <div className="space-y-6">
      <PageHeader
        title={label(name)}
        description={rec ? `${rec.family === "perp" ? "Perpetual" : "Options"} strategy on its own paper account of ${usd(rec.start, 0)}: every signal it gave, traded at the account's exits.` : "Every signal this strategy gave, on its own paper account."}
        actions={
          <>
            <Button asChild variant="ghost" size="sm"><Link href="/lab"><ArrowLeft /> Strategy Lab</Link></Button>
            <Select value={days} onValueChange={setDays}>
              <SelectTrigger size="sm" className="text-xs" aria-label="Period"><SelectValue /></SelectTrigger>
              <SelectContent align="end">
                <SelectItem value="7">Last 7 days</SelectItem>
                <SelectItem value="30">Last 30 days</SelectItem>
                <SelectItem value="90">Last 90 days</SelectItem>
              </SelectContent>
            </Select>
          </>
        }
      />
      <LoadError error={error} />
      {isLoading && !data && <Loading rows={6} />}
      {data && !rec && <Card><CardContent><Empty title="No trades in this period">Nothing from this strategy was traded in the last {days} days.</Empty></CardContent></Card>}

      {data && rec && (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Stat label="Account" hint={`started with ${usd(rec.start, 0)}`}>{usd(rec.equity)}</Stat>
            <Stat label="Net P&L" hint={signedPct(rec.return_pct)}><span className={pnlClass(rec.pnl)}>{signed(rec.pnl)}</span></Stat>
            <Stat label="Win rate" hint={`${rec.wins} of ${rec.trades} closed`}>{rec.win_rate === null ? "—" : `${num(rec.win_rate, 0)}%`}</Stat>
            <Stat label="Profit factor">{rec.profit_factor === null ? "—" : num(rec.profit_factor, 2)}</Stat>
            <Stat label="Total R" hint={`${rec.avg_r === null ? "—" : `${signed(rec.avg_r)}R`} a trade`}><R v={rec.total_r} /></Stat>
            <Stat label="Best / worst"><span className="text-profit">{signed(rec.best_r)}R</span> <span className="text-muted-foreground">/</span> <span className="text-loss">{signed(rec.worst_r)}R</span></Stat>
            <Stat label="Worst dip" hint="from its account's peak"><span className={rec.max_drawdown_pct ? "text-loss" : undefined}>{rec.max_drawdown_pct ? `-${num(rec.max_drawdown_pct, 1)}%` : "—"}</span></Stat>
            <Stat label="Trades" hint={`${rec.open} open · account took ${rec.taken}`}>{rec.trades + rec.open}</Stat>
          </div>
          {verdict && (
            <p className="flex flex-wrap items-center gap-2 text-[12.5px] text-muted-foreground">
              <Badge variant={verdict.tone}>{verdict.text}</Badge>
              {rec.ci_low_r !== null && rec.ci_high_r !== null ? `95% range of its average trade: ${signed(rec.ci_low_r)}R to ${signed(rec.ci_high_r)}R. A verdict needs about 30 closed trades.` : "A verdict needs about 30 closed trades."}
            </p>
          )}

          <Card>
            <CardHeader><CardTitle>Account</CardTitle></CardHeader>
            <CardContent><Equity d={data} /></CardContent>
          </Card>

          <Card>
            <CardHeader><CardTitle>Day by day</CardTitle></CardHeader>
            <CardContent><Daily d={data} /></CardContent>
          </Card>

          <div className="grid gap-4 md:grid-cols-2">
            <CutTable title="Results by coin" head="Coin" rows={data.coins.map((c) => ({ ...c, name: c.coin }))} />
            <CutTable title="How trades ended" head="Ended" rows={data.exits.map((c) => ({ ...c, name: c.exit }))} />
          </div>

          <StrategyTrades trades={data.trades} onOpen={setOpen} />
        </>
      )}

      <LabTradeDetail trade={open} label={label} onClose={() => setOpen(null)} />
    </div>
  );
}
