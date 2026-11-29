"use client";

// The strategy lab (GET /lab): every signal each strategy gave, traded on its own whether the
// account took it or not, so strategies can be compared on everything they said.

import { useState } from "react";

import { Leaderboard } from "@/components/lab/leaderboard";
import { OverlapMatrix } from "@/components/lab/overlap-matrix";
import { Scorecards } from "@/components/lab/scorecards";
import { TradesList } from "@/components/lab/trades-list";
import { PageHeader } from "@/components/shared/page";
import { Empty, LoadError, Loading, Notice } from "@/components/shared/states";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { usd } from "@/lib/format";
import { useApi } from "@/lib/live";
import type { LabResponse, StrategiesResponse } from "@/lib/types";

function Stat({ label, value, hint }: { label: string; value: string | number; hint?: string }) {
  return (
    <Card>
      <CardContent className="space-y-1 py-3">
        <p className="text-xs text-muted-foreground">{label}</p>
        <p className="num text-2xl font-semibold">{value}</p>
        {hint && <p className="text-[11.5px] text-muted-foreground">{hint}</p>}
      </CardContent>
    </Card>
  );
}

function Section({ title, description, children, flush }: { title: string; description: string; children: React.ReactNode; flush?: boolean }) {
  return (
    <Card>
      <CardHeader>
        <div className="space-y-1">
          <CardTitle>{title}</CardTitle>
          <p className="text-xs text-muted-foreground">{description}</p>
        </div>
      </CardHeader>
      <CardContent className={flush ? "px-0 pb-0" : undefined}>{children}</CardContent>
    </Card>
  );
}

export default function LabPage() {
  const [days, setDays] = useState("30");
  const { data, error, isLoading } = useApi<LabResponse>(`/lab?days=${days}`, { refreshInterval: 30_000 });
  const { data: info } = useApi<StrategiesResponse>("/strategies");
  const label = (name: string) => info?.strategies.find((s) => s.name === name)?.label ?? name;
  const ranked = [...(data?.strategies ?? [])].sort((a, b) => b.pnl - a.pnl);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Strategy Lab"
        description="Every signal each strategy gave, traded on its own paper account at the same exits — whether the real account took it or not. A position another strategy holds blocks nothing. Nothing here touches the account."
        actions={
          <Select value={days} onValueChange={setDays}>
            <SelectTrigger size="sm" className="text-xs" aria-label="Period">
              <SelectValue />
            </SelectTrigger>
            <SelectContent align="end">
              <SelectItem value="7">Last 7 days</SelectItem>
              <SelectItem value="30">Last 30 days</SelectItem>
              <SelectItem value="90">Last 90 days</SelectItem>
            </SelectContent>
          </Select>
        }
      />
      <LoadError error={error} />
      {isLoading && !data && <Loading rows={6} />}

      {data && !data.totals.trades && (
        <Card><CardContent><Empty title="No lab trades yet">Every signal a switched-on strategy gives from now on is traded here.</Empty></CardContent></Card>
      )}

      {data && data.totals.trades > 0 && (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Stat label="Lab trades" value={data.totals.trades} hint={`${data.totals.open} still open`} />
            <Stat label="The account took too" value={data.totals.taken} hint={`${data.totals.trades - data.totals.taken} only in the lab`} />
            <Stat label="Overlaps" value={data.totals.overlaps} hint="two strategies on one coin at once" />
            <Stat label="Opposite calls" value={data.totals.opposite} hint="one long while the other was short" />
          </div>

          <Notice>
            Every strategy trades its <b>own paper account</b> of {usd(ranked[0]?.start)}, sized like the paper broker: your risk per trade on
            that account&apos;s equity, fees in, margin held. <b>$</b> is what that account made. <b>R</b> is a trade&apos;s result in
            multiples of the risk it took, after costs (+2R made twice what it risked), so it compares every kind of strategy fairly.
            A signal its account cannot afford one contract of counts in R only.
          </Notice>

          <Section title="Who made money" description="Profit per strategy on its own account, on every signal it gave, best first.">
            <Leaderboard strategies={ranked} label={label} />
          </Section>

          <section className="space-y-3">
            <div className="space-y-1">
              <h2 className="text-sm font-semibold">Each strategy</h2>
              <p className="text-xs text-muted-foreground">
                The line is its account, trade by trade. A verdict needs about 30 closed trades. The bar at the bottom splits its trades
                into the ones the account also took and the ones only the lab traded — if &quot;only lab&quot; earns more, it is losing its best trades to the slot.
              </p>
            </div>
            <Scorecards strategies={ranked} label={label} />
          </section>

          <Section
            title="When strategies overlapped"
            description="Each row is one strategy against each column, on the trades where both held the same coin and pointed opposite ways."
          >
            {data.pairs.length ? (
              <OverlapMatrix pairs={data.pairs} order={ranked.map((s) => s.strategy)} label={label} />
            ) : (
              <Empty title="No overlaps yet">When two strategies hold the same coin at once, the pair is counted here.</Empty>
            )}
          </Section>

          <Section title="Every lab trade" description="Newest first. Filter by strategy, coin, result, or whether the account took it." flush>
            <TradesList trades={data.trades} label={label} />
          </Section>
        </>
      )}
    </div>
  );
}
