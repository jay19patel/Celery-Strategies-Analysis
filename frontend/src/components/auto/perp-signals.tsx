"use client";

import { useState } from "react";

import { Empty, LoadError } from "@/components/shared/states";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ago, num } from "@/lib/format";
import { useApi } from "@/lib/live";
import type { SignalRow, StrategiesResponse } from "@/lib/types";

/** The perpetual strategies' side of the page: what each saw on its last closed bar, and every signal that reached a broker. */
export function PerpSignals() {
  const [filter, setFilter] = useState("");
  const { data } = useApi<StrategiesResponse>("/strategies", { refreshInterval: 15_000 });
  const { data: signals, error } = useApi<SignalRow[]>(`/strategies/signals${filter ? `?strategy=${filter}` : ""}`, { refreshInterval: 15_000 });
  const perps = (data?.strategies ?? []).filter((s) => s.family === "perp");
  const label = (name: string) => perps.find((s) => s.name === name)?.label ?? name;

  return (
    <>
      <Card>
        <CardHeader>
          <CardTitle>Right now</CardTitle>
          <span className="text-[11.5px] text-muted-foreground">each perpetual strategy&apos;s answer on its last closed bar, shown live and not stored unless it opened or failed</span>
        </CardHeader>
        <div>
          {perps.map((s) => (
            <div key={s.name} className="border-b border-slate-100 px-4 py-3 last:border-0">
              <div className="flex flex-wrap items-center gap-2 text-[12.5px]">
                <span className="font-semibold">{s.label}</span>
                <Badge variant={s.config.enabled ? "profit" : "default"}>{s.config.enabled ? "on" : "off"}</Badge>
                <Badge variant="outline" className="num">{s.interval}</Badge>
                <span className="text-muted-foreground">{s.underlyings_on.join(" · ") || "no symbol"}</span>
              </div>
              {s.latest.length === 0 && <p className="mt-1 text-[12px] text-muted-foreground">No closed bar read yet.</p>}
              {s.latest.map((ev, i) => (
                <p key={i} className="mt-1 text-[12px] text-slate-700">
                  <span className="num mr-1.5 font-semibold">{ev.symbol}</span>
                  {ev.reason}
                </p>
              ))}
            </div>
          ))}
        </div>
      </Card>

      <Card>
        <CardHeader>
          <div className="space-y-1">
            <CardTitle>
              Signals <span className="num font-normal text-muted-foreground">{signals?.length ?? 0}</span>
            </CardTitle>
            <p className="text-xs text-muted-foreground">Every position a perpetual strategy opened, and every error, with why.</p>
          </div>
          <Select value={filter || "all"} onValueChange={(v) => setFilter(v === "all" ? "" : v)}>
            <SelectTrigger size="sm" className="text-xs" aria-label="Filter by strategy">
              <SelectValue />
            </SelectTrigger>
            <SelectContent align="end">
              <SelectItem value="all">All strategies</SelectItem>
              {perps.map((s) => (
                <SelectItem key={s.name} value={s.name}>{s.label}</SelectItem>
              ))}
            </SelectContent>
          </Select>
        </CardHeader>
        <CardContent className={signals && signals.length > 0 ? "p-0" : undefined}>
          <LoadError error={error} />
          {signals && signals.length > 0 ? (
            <div className="overflow-x-auto">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="w-24">When</TableHead>
                    <TableHead>Symbol</TableHead>
                    <TableHead>Strategy</TableHead>
                    <TableHead>Side</TableHead>
                    <TableHead>Action</TableHead>
                    <TableHead>Entry</TableHead>
                    <TableHead>Stop</TableHead>
                    <TableHead>Target</TableHead>
                    <TableHead>Why</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {signals.map((sig) => (
                    <TableRow key={sig.id}>
                      <TableCell className="num text-muted-foreground">{ago(sig.ts)}</TableCell>
                      <TableCell className="num font-semibold">{sig.symbol}</TableCell>
                      <TableCell>{label(sig.strategy)}</TableCell>
                      <TableCell>{sig.side ? <Badge variant={sig.side === "buy" ? "profit" : "loss"}>{sig.side}</Badge> : "—"}</TableCell>
                      <TableCell><Badge variant={sig.action === "open" ? "primary" : sig.action === "error" ? "loss" : "outline"}>{sig.action}</Badge></TableCell>
                      <TableCell className="num">{sig.entry ? num(sig.entry, 2) : "—"}</TableCell>
                      <TableCell className="num text-loss">{sig.stop ? num(sig.stop, 2) : "—"}</TableCell>
                      <TableCell className="num text-profit">{sig.target ? num(sig.target, 2) : "—"}</TableCell>
                      <TableCell className="min-w-64 whitespace-normal text-muted-foreground">{sig.reason}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          ) : (
            <Empty title="No signals yet">A perpetual strategy checks every closed bar; when one opens a position, it is listed here with its reason.</Empty>
          )}
        </CardContent>
      </Card>
    </>
  );
}
