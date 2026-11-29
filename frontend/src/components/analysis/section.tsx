"use client";

// The results of one account, cut any way: period, strategy, symbol, side, or a single day picked from
// the chart or the calendar. Every view below the filters follows them, the trades table included; a
// trade opens its detail. The main account (Performance) and each lab strategy show exactly this.

import { useMemo, useState } from "react";
import { CalendarDays, Clock, Crosshair, Layers, LineChart, ListX, Scale, X } from "lucide-react";

import { breakdown, daily, filterTrades, summarise, WEEKDAYS, when, type Filters, type Group, type Side, type Trade } from "@/components/analysis/derive";
import { PnlHistory } from "@/components/analysis/pnl-history";
import { TradesTable } from "@/components/analysis/trades-table";
import { BiggestLosses, Breakdown, Chips, HourBars, Kpis, MonthCalendar } from "@/components/analysis/views";
import { Empty } from "@/components/shared/states";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { cn } from "@/lib/utils";

const RANGES = [
  { value: "7", label: "7 days" },
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days" },
  { value: "0", label: "All time" },
];
const SIDES: { value: Side; label: string }[] = [
  { value: "long", label: "Long" },
  { value: "short", label: "Short" },
  { value: "credit", label: "Credit (sold options)" },
  { value: "debit", label: "Debit (bought options)" },
];
const SIDE_LABEL: Record<string, string> = Object.fromEntries(SIDES.map((s) => [s.value, s.label]));

export function ResultsSection({ trades, tz, onOpen }: { trades: Trade[]; tz: string; onOpen: (t: Trade) => void }) {
  const [f, setF] = useState<Filters>({ strategies: [], symbols: [], sides: [], days: 0, day: "" });
  const set = (change: Partial<Filters>) => setF((x) => ({ ...x, ...change }));
  const toggle = (key: "strategies" | "symbols" | "sides", value: string) =>
    setF((x) => ({ ...x, [key]: (x[key] as string[]).includes(value) ? (x[key] as string[]).filter((v) => v !== value) : [...(x[key] as string[]), value] }));
  const pickDay = (day: string) => set({ day: f.day === day ? "" : day });

  const [now] = useState(() => Date.now() / 1000); // the page's own moment: the calendar's today
  const today = when(now, tz).day;
  const labels = useMemo(() => Object.fromEntries(trades.map((t) => [t.strategy, t.label])), [trades]);
  const strategies = Object.keys(labels).sort((a, b) => labels[a].localeCompare(labels[b]));
  const symbols = [...new Set(trades.map((t) => t.underlying))].sort();
  const sides = SIDES.filter((s) => trades.some((t) => t.side === s.value));
  const rows = useMemo(() => filterTrades(trades, f, tz), [trades, f, tz]);
  const s = useMemo(() => summarise(rows, tz), [rows, tz]);
  const byDay = useMemo(() => daily(rows, tz), [rows, tz]);
  const days = useMemo(() => Object.fromEntries(breakdown(rows, (r) => when(r.closed_at ?? 0, tz).day).map((g) => [g.key, g])), [rows, tz]);
  const weekdays = useMemo(() => {
    const by = Object.fromEntries(breakdown(rows, (r) => WEEKDAYS[when(r.closed_at ?? 0, tz).weekday]).map((g) => [g.key, g]));
    return WEEKDAYS.flatMap((w) => (by[w] ? [by[w]] : []));
  }, [rows, tz]);
  const hours = useMemo(() => {
    const by = Object.fromEntries(breakdown(rows, (r) => String(when(r.closed_at ?? 0, tz).hour)).map((g) => [g.key, g]));
    return Array.from({ length: 24 }, (_, h): Group => by[h] ?? { key: String(h), trades: 0, wins: 0, pnl: 0, best: 0, worst: 0 });
  }, [rows, tz]);
  const [month, setMonth] = useState(today.slice(0, 7));

  return (
    <>
      <Card>
        <CardContent className="space-y-3 py-4">
          <Chips label="Period" single options={RANGES} value={[String(f.days)]} onChange={([v]) => set({ days: Number(v) })} />
          {strategies.length > 1 && (
            <Chips label="Strategy" options={strategies.map((k) => ({ value: k, label: labels[k] }))} value={f.strategies} onChange={(v) => set({ strategies: v })} />
          )}
          {symbols.length > 1 && <Chips label="Symbol" options={symbols.map((k) => ({ value: k, label: k }))} value={f.symbols} onChange={(v) => set({ symbols: v })} />}
          {sides.length > 1 && <Chips label="Side" options={sides} value={f.sides} onChange={(v) => set({ sides: v })} />}
          {f.day && (
            <div className="flex items-center gap-2 text-[12.5px]">
              <span className="w-20 shrink-0 text-[11.5px] font-medium text-muted-foreground">Day</span>
              <Button size="xs" className="rounded-full" onClick={() => set({ day: "" })}>
                {new Date(`${f.day}T00:00:00Z`).toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" })} <X />
              </Button>
            </div>
          )}
        </CardContent>
      </Card>

      {!rows.length ? (
        <Empty title="No closed trade matches">Widen the period or clear a filter.</Empty>
      ) : (
        <>
          <Kpis s={s} />

          <Card>
            <CardHeader>
              <CardTitle>
                <LineChart className="size-4 text-slate-400" /> P&amp;L day by day
                <span className="text-xs font-normal text-muted-foreground">bars per day, line is the running total · tap a bar to keep that day</span>
              </CardTitle>
            </CardHeader>
            <CardContent><PnlHistory daily={byDay} onDay={pickDay} /></CardContent>
          </Card>

          <div className="grid gap-5 xl:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
            <Card>
              <CardHeader>
                <CardTitle>
                  <CalendarDays className="size-4 text-slate-400" /> Calendar
                  <span className="text-xs font-normal text-muted-foreground">green made money, red lost it · tap a day to keep it</span>
                </CardTitle>
              </CardHeader>
              <CardContent>
                <MonthCalendar month={month} days={days} selected={f.day} today={today} onMonth={setMonth} onDay={pickDay} />
              </CardContent>
            </Card>
            <Card>
              <CardHeader>
                <CardTitle>
                  <Clock className="size-4 text-slate-400" /> By weekday and hour
                  <span className="text-xs font-normal text-muted-foreground">when each trade closed, {tz}</span>
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-5">
                <Breakdown rows={weekdays} labelOf={(k) => k} />
                <div>
                  <div className="mb-2 text-[11.5px] font-medium text-muted-foreground">Hour of the day <span className="font-normal">· profit up, loss down</span></div>
                  <HourBars hours={hours} />
                </div>
              </CardContent>
            </Card>
          </div>

          <div className={cn("grid gap-5", strategies.length > 1 ? "lg:grid-cols-3" : "lg:grid-cols-2")}>
            {strategies.length > 1 && (
              <Card>
                <CardHeader><CardTitle><Crosshair className="size-4 text-slate-400" /> By strategy</CardTitle></CardHeader>
                <CardContent>
                  <Breakdown rows={breakdown(rows, (r) => r.strategy)} labelOf={(k) => labels[k] ?? k} onPick={(k) => toggle("strategies", k)} picked={f.strategies} />
                </CardContent>
              </Card>
            )}
            <Card>
              <CardHeader><CardTitle><Layers className="size-4 text-slate-400" /> By symbol</CardTitle></CardHeader>
              <CardContent>
                <Breakdown rows={breakdown(rows, (r) => r.underlying)} labelOf={(k) => k} onPick={(k) => toggle("symbols", k)} picked={f.symbols} />
              </CardContent>
            </Card>
            <Card>
              <CardHeader><CardTitle><Scale className="size-4 text-slate-400" /> By side</CardTitle></CardHeader>
              <CardContent>
                <Breakdown rows={breakdown(rows, (r) => r.side)} labelOf={(k) => SIDE_LABEL[k] ?? k} onPick={(k) => toggle("sides", k)} picked={f.sides} />
              </CardContent>
            </Card>
          </div>

          <Card>
            <CardHeader>
              <CardTitle><ListX className="size-4 text-slate-400" /> Biggest losses <span className="text-xs font-normal text-muted-foreground">when, what and why · tap one for its detail</span></CardTitle>
            </CardHeader>
            <CardContent><BiggestLosses rows={rows} onOpen={onOpen} /></CardContent>
          </Card>

          <TradesTable rows={rows} onOpen={onOpen} />
        </>
      )}
    </>
  );
}
