"use client";

import { useState } from "react";

import { DIRECTION, R } from "@/components/lab/shared";
import { Pager } from "@/components/shared/pager";
import { Empty } from "@/components/shared/states";
import { Badge } from "@/components/ui/badge";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ago, dateTime, num, pnlClass, signed } from "@/lib/format";
import type { LabTradeRow } from "@/lib/types";
import { cn } from "@/lib/utils";

const PER_PAGE = 15;

type Filters = { strategy: string; coin: string; result: string; account: string };

const MATCH: Record<string, (t: LabTradeRow) => boolean> = {
  open: (t) => t.status === "open",
  won: (t) => (t.r ?? 0) > 0,
  lost: (t) => t.r !== null && t.r <= 0,
  taken: (t) => t.taken,
  lab: (t) => !t.taken,
};

function Pick({ value, onChange, label, options }: { value: string; onChange: (v: string) => void; label: string; options: [string, string][] }) {
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger size="sm" className="text-xs" aria-label={label}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {options.map(([v, text]) => (
          <SelectItem key={v} value={v}>{text}</SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

export function TradesList({ trades, label }: { trades: LabTradeRow[]; label: (name: string) => string }) {
  const [f, setF] = useState<Filters>({ strategy: "all", coin: "all", result: "all", account: "all" });
  const [page, setPage] = useState(1);
  const set = (k: keyof Filters) => (v: string) => {
    setF((prev) => ({ ...prev, [k]: v }));
    setPage(1);
  };

  const strategies = [...new Set(trades.map((t) => t.strategy))].sort();
  const coins = [...new Set(trades.map((t) => t.underlying))].sort();
  const rows = trades.filter((t) =>
    (f.strategy === "all" || t.strategy === f.strategy) && (f.coin === "all" || t.underlying === f.coin)
    && (f.result === "all" || MATCH[f.result](t)) && (f.account === "all" || MATCH[f.account](t)));
  const pages = Math.max(1, Math.ceil(rows.length / PER_PAGE));
  const current = Math.min(page, pages);
  const shown = rows.slice((current - 1) * PER_PAGE, current * PER_PAGE);

  return (
    <div>
      <div className="flex flex-wrap gap-2 px-4 pb-3">
        <Pick value={f.strategy} onChange={set("strategy")} label="Strategy" options={[["all", "All strategies"], ...strategies.map((s): [string, string] => [s, label(s)])]} />
        <Pick value={f.coin} onChange={set("coin")} label="Coin" options={[["all", "All coins"], ...coins.map((c): [string, string] => [c, c])]} />
        <Pick value={f.result} onChange={set("result")} label="Result" options={[["all", "Any result"], ["won", "Won"], ["lost", "Lost"], ["open", "Still open"]]} />
        <Pick value={f.account} onChange={set("account")} label="Account" options={[["all", "Taken or not"], ["taken", "Account took it"], ["lab", "Only in the lab"]]} />
      </div>
      {shown.length ? (
        <>
          <div className="overflow-x-auto">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-24">Opened</TableHead>
                  <TableHead>Strategy</TableHead>
                  <TableHead>Coin</TableHead>
                  <TableHead>Way</TableHead>
                  <TableHead>Size</TableHead>
                  <TableHead>Result</TableHead>
                  <TableHead>$</TableHead>
                  <TableHead>Exit</TableHead>
                  <TableHead>The account</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {shown.map((t) => (
                  <TableRow key={t.id}>
                    <TableCell className="num text-muted-foreground" title={dateTime(t.opened_at)}>{ago(t.opened_at)}</TableCell>
                    <TableCell className="font-medium">{label(t.strategy)}</TableCell>
                    <TableCell className="num font-semibold">{t.underlying}</TableCell>
                    <TableCell><Badge variant={DIRECTION[t.direction].tone}>{DIRECTION[t.direction].text}</Badge></TableCell>
                    <TableCell className="num text-muted-foreground">{t.qty ? num(t.qty, 0) : "—"}</TableCell>
                    <TableCell>{t.status === "open" ? <Badge variant="primary">open</Badge> : <R v={t.r} />}</TableCell>
                    <TableCell className={cn("num", pnlClass(t.pnl))}>{t.pnl === null ? "—" : signed(t.pnl)}</TableCell>
                    <TableCell className="min-w-36 whitespace-normal text-muted-foreground">{t.exit_reason || "—"}</TableCell>
                    <TableCell className="min-w-56 whitespace-normal">
                      {t.taken ? <Badge variant="profit">took it too</Badge> : <span className="text-muted-foreground">{t.note || "did not take it"}</span>}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
          <Pager data={{ rows: shown, total: rows.length, page: current, pages, size: PER_PAGE }} label="lab trades" onPage={setPage} />
        </>
      ) : (
        <Empty title="No trades match">Change a filter above.</Empty>
      )}
    </div>
  );
}
