"use client";

import { useState } from "react";

import { Empty } from "@/components/shared/states";
import { Badge } from "@/components/ui/badge";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ago } from "@/lib/format";
import { useApi } from "@/lib/live";
import type { DiscoveryEvent, DiscoveryReport } from "@/lib/types";

const TRADE_EVENTS = ["entry", "exit"];
const TONE = { validated: "profit", generated: "primary", recommend: "primary", rejected: "loss", pause: "loss", stage: "default" } as const;

const name = (s?: string) => (s ?? "").replace(/_/g, " ");

function line(e: DiscoveryEvent): string {
  if (e.failed?.length) return `failed: ${e.failed.join(" · ")}`;
  const params = e.params ? Object.entries(e.params as Record<string, number>).map(([k, v]) => `${k} ${v}`).join(", ") : "";
  return [params, e.why].filter(Boolean).join(" — ") || (e.reason as string | undefined) || "";
}

export function DiscoveryLog() {
  const [view, setView] = useState("decisions");
  const { data } = useApi<DiscoveryReport | null>("/auto/discovery", { refreshInterval: 60_000 });
  const events = (data?.audit ?? []).filter((e) => TRADE_EVENTS.includes(e.event) === (view === "trades")).slice().reverse();

  return (
    <Card>
      <CardHeader>
        <CardTitle>Discovery log</CardTitle>
        <span className="text-[11.5px] text-muted-foreground">
          {data ? `last offline run ${ago(data.generated_at)}` : "why a strategy was generated, validated, paused or retired"}
        </span>
        <Tabs value={view} onValueChange={setView}>
          <TabsList>
            <TabsTrigger value="decisions">Decisions</TabsTrigger>
            <TabsTrigger value="trades">Replayed trades</TabsTrigger>
          </TabsList>
        </Tabs>
      </CardHeader>
      {!data && <Empty title="No discovery run yet">Run <code>python -m app.discovery.run</code> in backend/; its log appears here.</Empty>}
      {data && view === "decisions" && (
        <div className="border-b border-slate-100 px-4 py-3">
          {data.candidates.map((c) => (
            <div key={c.strategy} className="flex flex-wrap items-center gap-x-2 gap-y-1 py-1 text-[12.5px]">
              <span className="font-medium capitalize">{name(c.strategy)}</span>
              <Badge variant={c.passed ? "profit" : "outline"}>{c.stage}</Badge>
              {c.out_of_sample && <span className="num text-muted-foreground">held-out {c.out_of_sample.trades} trades · {c.out_of_sample.expectancy_r ?? "—"}R</span>}
              {c.checks?.filter((k) => !k.passed).map((k) => (
                <Badge key={k.name} variant="loss">{name(k.name)} {k.value ?? "—"} {k.kind === "min" ? "<" : ">"} {k.limit}</Badge>
              ))}
              {c.reason && <span className="text-muted-foreground">{c.reason}</span>}
            </div>
          ))}
        </div>
      )}
      {data && events.length === 0 && <Empty title="Nothing logged">This run has no {view === "trades" ? "replayed trades" : "decisions"}.</Empty>}
      <div className="max-h-[420px] overflow-y-auto">
        {events.map((e, i) => (
          <div key={i} className="flex items-start gap-3 border-b border-slate-100 px-4 py-2.5 last:border-0">
            <Badge variant={TONE[e.event as keyof typeof TONE] ?? "default"} className="w-20 shrink-0 justify-center uppercase">{e.event}</Badge>
            <span className="min-w-0 flex-1 text-[12.5px] text-slate-700">
              {e.strategy && <span className="mr-1.5 font-medium capitalize">{name(e.strategy)} ·</span>}
              {line(e)}
            </span>
          </div>
        ))}
      </div>
    </Card>
  );
}
