"use client";

// Every signal one strategy gave, as the main account lists its closed trades: filter, page, and a click
// opens the trade's own detail.

import { useMemo, useState } from "react";
import { ChevronRight, History } from "lucide-react";

import { DIRECTION, R } from "@/components/lab/shared";
import { duration } from "@/components/performance/derive";
import { Pager } from "@/components/shared/pager";
import { Empty } from "@/components/shared/states";
import { Pnl } from "@/components/shared/money";
import { Badge } from "@/components/ui/badge";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { dateTime, num, price, signedPct, usd } from "@/lib/format";
import type { LabTradeFull } from "@/lib/types";
import { cn } from "@/lib/utils";

const PER = [10, 25, 50, 100];
type Outcome = "all" | "win" | "loss" | "open";

const MATCH: Record<Outcome, (t: LabTradeFull) => boolean> = {
  all: () => true,
  win: (t) => (t.r ?? 0) > 0,
  loss: (t) => t.r !== null && t.r <= 0,
  open: (t) => t.status === "open",
};

/** The way out in a word: "settled at expiry on 88,412" is "settled at expiry". */
const way = (reason: string) => reason.split(" on ")[0].split(":")[0] || "—";

export function StrategyTrades({ trades, onOpen }: { trades: LabTradeFull[]; onOpen: (t: LabTradeFull) => void }) {
  const [outcome, setOutcome] = useState<Outcome>("all");
  const [coin, setCoin] = useState("all");
  const [q, setQ] = useState("");
  const [per, setPer] = useState(25);
  const [page, setPage] = useState(1);

  const coins = useMemo(() => [...new Set(trades.map((t) => t.underlying))].sort(), [trades]);
  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return trades.filter((t) =>
      MATCH[outcome](t) && (coin === "all" || t.underlying === coin)
      && (!needle || [t.reason, t.exit_reason, t.note, t.symbol, t.id].join(" ").toLowerCase().includes(needle)));
  }, [trades, outcome, coin, q]);
  const pages = Math.max(1, Math.ceil(rows.length / per));
  const current = Math.min(page, pages);
  const shown = rows.slice((current - 1) * per, current * per);
  const reset = <T,>(set: (v: T) => void) => (v: T) => { set(v); setPage(1); };
  const net = rows.reduce((sum, t) => sum + (t.pnl ?? 0), 0);
  const wins = rows.filter(MATCH.win).length;
  const done = rows.filter((t) => t.r !== null).length;

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <History className="size-4 text-slate-400" /> Every signal
          <span className="text-xs font-normal text-muted-foreground">{rows.length} trade{rows.length === 1 ? "" : "s"}</span>
        </CardTitle>
        <div className="grid w-full grid-cols-[1fr_auto] gap-2 sm:flex sm:w-auto sm:flex-wrap sm:items-center">
          <Select value={coin} onValueChange={reset(setCoin)}>
            <SelectTrigger size="sm" className="w-full text-[12.5px] sm:w-32" aria-label="Coin">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All coins</SelectItem>
              {coins.map((c) => <SelectItem key={c} value={c}>{c}</SelectItem>)}
            </SelectContent>
          </Select>
          <Tabs className="col-span-2 row-start-2" value={outcome} onValueChange={(v) => reset(setOutcome)(v as Outcome)}>
            <TabsList className="h-8 w-full sm:w-fit">
              <TabsTrigger value="all">All</TabsTrigger>
              <TabsTrigger value="win">Wins</TabsTrigger>
              <TabsTrigger value="loss">Losses</TabsTrigger>
              <TabsTrigger value="open">Open</TabsTrigger>
            </TabsList>
          </Tabs>
          <Input value={q} onChange={(e) => reset(setQ)(e.target.value)} placeholder="Signal, exit, note…" className="col-span-2 h-9 w-full text-[12.5px] sm:h-8 sm:w-48" />
          <Select value={String(per)} onValueChange={(v) => reset(setPer)(Number(v))}>
            <SelectTrigger size="sm" className="col-start-2 row-start-1 w-20 text-[12.5px]" aria-label="Trades per page">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {PER.map((n) => <SelectItem key={n} value={String(n)}>{n}</SelectItem>)}
            </SelectContent>
          </Select>
        </div>
      </CardHeader>
      <div className="flex flex-wrap gap-x-5 gap-y-1 border-b border-slate-100 bg-slate-50/50 px-4 py-2 text-[12px]">
        <span>Net <Pnl value={net} className="text-[12px]" /></span>
        <span>Win rate <b className="num">{done ? `${num((100 * wins) / done, 0)}%` : "—"}</b> <span className="text-muted-foreground">({wins} of {done} closed)</span></span>
      </div>
      {!shown.length ? (
        <Empty title="No trades match">Change a filter above.</Empty>
      ) : (
        <div className="overflow-x-auto">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="w-6" />
                <TableHead>Opened</TableHead>
                <TableHead>Coin</TableHead>
                <TableHead>Way</TableHead>
                <TableHead className="text-right">Size</TableHead>
                <TableHead className="text-right">Entry</TableHead>
                <TableHead className="text-right">Exit</TableHead>
                <TableHead className="text-right">Net P&L</TableHead>
                <TableHead className="text-right">Return</TableHead>
                <TableHead className="text-right">R</TableHead>
                <TableHead className="text-right">Account</TableHead>
                <TableHead>Held</TableHead>
                <TableHead>Ended</TableHead>
                <TableHead>The account</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {shown.map((t) => (
                <TableRow key={t.id} className="cursor-pointer" onClick={() => onOpen(t)}>
                  <TableCell className="pr-0"><ChevronRight className="size-3.5 text-slate-400" /></TableCell>
                  <TableCell className="num text-[11.5px] text-slate-500">{dateTime(t.opened_at)}</TableCell>
                  <TableCell className="num font-semibold">{t.underlying}</TableCell>
                  <TableCell><Badge variant={DIRECTION[t.direction].tone}>{DIRECTION[t.direction].text}</Badge></TableCell>
                  <TableCell className="num text-right">{num(t.qty, 0)}</TableCell>
                  <TableCell className="num text-right">{t.family === "perp" ? price(t.entry) : "—"}</TableCell>
                  <TableCell className="num text-right">{t.family === "perp" ? (t.status === "open" ? "open" : price(t.exit_price)) : "—"}</TableCell>
                  <TableCell className="text-right">{t.status === "open" ? <Badge variant="primary">open</Badge> : <Pnl value={t.pnl} />}</TableCell>
                  <TableCell className={cn("num text-right", (t.pnl_pct ?? 0) >= 0 ? "text-profit" : "text-loss")}>{t.pnl_pct === null ? "—" : signedPct(t.pnl_pct)}</TableCell>
                  <TableCell className="text-right"><R v={t.r} /></TableCell>
                  <TableCell className="num text-right text-muted-foreground">{t.equity_after === undefined ? "—" : usd(t.equity_after, 2)}</TableCell>
                  <TableCell className="text-muted-foreground">{t.closed_at ? duration(t.closed_at - t.opened_at) : "—"}</TableCell>
                  <TableCell>{t.status === "open" ? "—" : <Badge title={t.exit_reason}>{way(t.exit_reason)}</Badge>}</TableCell>
                  <TableCell>{t.taken ? <Badge variant="profit">took it too</Badge> : <span className="text-muted-foreground">only lab</span>}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      <Pager data={{ rows: shown, total: rows.length, page: current, pages, size: per }} label="trades" onPage={setPage} />
    </Card>
  );
}
