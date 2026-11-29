"use client";

// The closed trades the filters above kept, newest first, the same table on every results page; a row
// opens the trade's own detail.

import { useMemo, useState } from "react";
import { ChevronRight, History } from "lucide-react";

import { duration, holdSeconds, reasonKind, type Trade } from "@/components/analysis/derive";
import { R } from "@/components/lab/shared";
import { Pnl } from "@/components/shared/money";
import { Empty } from "@/components/shared/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { dateTime, num, pnlClass, price } from "@/lib/format";
import { cn } from "@/lib/utils";

type Outcome = "all" | "win" | "loss";
const SIDE_TONE = { long: "profit", short: "loss", credit: "primary", debit: "outline", neutral: "outline" } as const;

function Ret({ t }: { t: Trade }) {
  return <span className={cn("num", pnlClass(t.pnl))}>{t.ret === null ? "—" : `${num(t.ret, 2)}%`}</span>;
}

/** A trade on a phone: the row's numbers stacked; a tap opens its detail. */
function TradeCard({ t, onOpen }: { t: Trade; onOpen: () => void }) {
  return (
    <button type="button" onClick={onOpen} className="block w-full px-4 py-3 text-left active:bg-slate-50">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="text-[13.5px] font-semibold leading-snug">{t.label}</div>
          <div className="mt-0.5 flex flex-wrap items-center gap-1 text-[11.5px] text-muted-foreground">
            <span className="font-medium text-slate-700">{t.underlying}</span>
            <Badge variant={SIDE_TONE[t.side]}>{t.side}</Badge>
            {t.tags.map((tag) => <Badge key={tag} variant="outline">{tag}</Badge>)}
          </div>
        </div>
        <div className="shrink-0 text-right">
          <Pnl value={t.pnl} className="text-[15px]" />
          <div className="text-[11px]"><Ret t={t} />{t.r !== null && <> · <R v={t.r} /></>}</div>
        </div>
      </div>
      <div className="mt-2 flex items-center justify-between gap-2 text-[11px] text-muted-foreground">
        <span className="num leading-snug">{dateTime(t.closed_at)} · {num(t.qty, 0)} {t.unit} · {duration(holdSeconds(t))}</span>
        <span className="flex shrink-0 items-center gap-1">
          <Badge title={t.ended}>{reasonKind(t.ended)}</Badge>
          <ChevronRight className="size-3.5 text-slate-400" />
        </span>
      </div>
    </button>
  );
}

export function TradesTable({ rows, onOpen }: { rows: Trade[]; onOpen: (t: Trade) => void }) {
  const [outcome, setOutcome] = useState<Outcome>("all");
  const [q, setQ] = useState("");
  const [per, setPer] = useState(25);
  const [page, setPage] = useState(1);

  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return [...rows]
      .sort((a, b) => (b.closed_at ?? 0) - (a.closed_at ?? 0))
      .filter((t) =>
        (outcome === "all" || (outcome === "win" ? (t.pnl ?? 0) > 0 : (t.pnl ?? 0) <= 0))
        && (!needle || [t.label, t.underlying, t.ended, t.id, ...t.tags].join(" ").toLowerCase().includes(needle)));
  }, [rows, outcome, q]);
  const many = new Set(rows.map((t) => t.strategy)).size > 1; // one strategy's page needs no strategy column
  const withR = rows.some((t) => t.r !== null);
  const pages = Math.max(1, Math.ceil(filtered.length / per));
  const current = Math.min(page, pages);
  const shown = filtered.slice((current - 1) * per, current * per);
  const go = (p: number) => setPage(Math.min(pages, Math.max(1, p)));

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <History className="size-4 text-slate-400" /> Trades
          <span className="text-xs font-normal text-muted-foreground">{filtered.length} closed</span>
        </CardTitle>
        <div className="grid w-full grid-cols-[1fr_auto] gap-2 sm:flex sm:w-auto sm:items-center">
          <Tabs value={outcome} onValueChange={(v) => { setOutcome(v as Outcome); setPage(1); }}>
            <TabsList className="h-8 w-full sm:w-fit">
              <TabsTrigger value="all">All</TabsTrigger>
              <TabsTrigger value="win">Wins</TabsTrigger>
              <TabsTrigger value="loss">Losses</TabsTrigger>
            </TabsList>
          </Tabs>
          <Select value={String(per)} onValueChange={(v) => { setPer(Number(v)); setPage(1); }}>
            <SelectTrigger size="sm" className="w-20 text-[12.5px]" aria-label="Trades per page"><SelectValue /></SelectTrigger>
            <SelectContent>
              {[10, 25, 50, 100].map((n) => <SelectItem key={n} value={String(n)}>{n}</SelectItem>)}
            </SelectContent>
          </Select>
          <Input value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} placeholder="Symbol, reason, id…" className="col-span-2 h-9 w-full text-[12.5px] sm:h-8 sm:w-48" />
        </div>
      </CardHeader>
      {!shown.length ? (
        <Empty title="No trade matches" />
      ) : (
        <>
          <div className="divide-y divide-slate-100 md:hidden">
            {shown.map((t) => <TradeCard key={t.id} t={t} onOpen={() => onOpen(t)} />)}
          </div>
          <Table className="hidden md:table">
            <TableHeader>
              <TableRow>
                <TableHead className="w-6" />
                <TableHead>Closed</TableHead>
                {many && <TableHead>Strategy</TableHead>}
                <TableHead>Coin</TableHead>
                <TableHead>Side</TableHead>
                <TableHead className="text-right">Size</TableHead>
                <TableHead className="text-right">In → out</TableHead>
                <TableHead className="text-right">Net P&L</TableHead>
                <TableHead className="text-right">Return</TableHead>
                {withR && <TableHead className="text-right">R</TableHead>}
                <TableHead>Held</TableHead>
                <TableHead>Ended</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {shown.map((t) => (
                <TableRow key={t.id} className="cursor-pointer" onClick={() => onOpen(t)}>
                  <TableCell className="pr-0"><ChevronRight className="size-3.5 text-slate-400" /></TableCell>
                  <TableCell className="num text-[11.5px] text-slate-500">{dateTime(t.closed_at)}</TableCell>
                  {many && <TableCell className="max-w-56 whitespace-normal font-medium leading-snug">{t.label}</TableCell>}
                  <TableCell className="font-medium">{t.underlying}</TableCell>
                  <TableCell>
                    <div className="flex flex-wrap gap-1">
                      <Badge variant={SIDE_TONE[t.side]}>{t.side}</Badge>
                      {t.tags.map((tag) => <Badge key={tag} variant="outline">{tag}</Badge>)}
                    </div>
                  </TableCell>
                  <TableCell className="num text-right">{num(t.qty, 0)}</TableCell>
                  <TableCell className="num text-right text-muted-foreground">{t.entry === null ? "—" : `${price(t.entry)} → ${price(t.exit)}`}</TableCell>
                  <TableCell className="text-right"><Pnl value={t.pnl} /></TableCell>
                  <TableCell className="text-right"><Ret t={t} /></TableCell>
                  {withR && <TableCell className="text-right"><R v={t.r} /></TableCell>}
                  <TableCell className="text-muted-foreground">{duration(holdSeconds(t))}</TableCell>
                  <TableCell><Badge title={t.ended}>{reasonKind(t.ended)}</Badge></TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </>
      )}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 px-4 py-3 text-[12px]">
        <span className="num text-muted-foreground">
          {filtered.length ? `${(current - 1) * per + 1}–${Math.min(filtered.length, current * per)} of ${filtered.length}` : "0 of 0"}
        </span>
        <div className="flex items-center gap-1">
          <Button variant="outline" size="xs" disabled={current === 1} onClick={() => go(current - 1)}>‹</Button>
          <span className="num px-2 text-muted-foreground">{current} / {pages}</span>
          <Button variant="outline" size="xs" disabled={current === pages} onClick={() => go(current + 1)}>›</Button>
        </div>
      </div>
    </Card>
  );
}
