"use client";

// The main account's results: its balance in a line, then every closed trade cut any way (the same view
// each lab strategy has), and any trade opens its detail.

import { useMemo, useState } from "react";
import Link from "next/link";
import { RotateCcw } from "lucide-react";
import { toast } from "sonner";

import { fromStructure } from "@/components/analysis/derive";
import { ResultsSection } from "@/components/analysis/section";
import { PositionDetail } from "@/components/positions/position-detail";
import { Confirm } from "@/components/shared/confirm";
import { PageHeader } from "@/components/shared/page";
import { Empty, LoadError, Loading } from "@/components/shared/states";
import { Button } from "@/components/ui/button";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api } from "@/lib/api";
import { pct, signedPct, titleCase, usd } from "@/lib/format";
import { useApi } from "@/lib/live";
import type { Accounts, Broker, SettingsResponse, Stats, StrategiesResponse, Structure } from "@/lib/types";

export default function PerformancePage() {
  const [broker, setBroker] = useState<Broker>("paper");
  const [detail, setDetail] = useState<string | null>(null);
  const accounts = useApi<Accounts>("/portfolio/accounts", { refreshInterval: 15_000 });
  const settings = useApi<SettingsResponse>("/settings");
  const catalog = useApi<StrategiesResponse>("/strategies");
  const stats = useApi<Stats>(`/portfolio/stats?broker=${broker}`, { refreshInterval: 15_000 });
  const closed = useApi<Structure[]>(`/trading/structures?status=closed&broker=${broker}&limit=1000`, { refreshInterval: 15_000 });

  const tz = String(settings.data?.values.day_timezone ?? "Asia/Kolkata");
  const raw = accounts.data?.accounts[broker];
  const account = raw && !("error" in raw) ? raw : undefined;
  const start = broker === "paper" && account && typeof account.extra.starting_balance === "number" ? account.extra.starting_balance : 0;
  const o = stats.data?.overall;
  const trades = useMemo(() => {
    const names = Object.fromEntries((catalog.data?.strategies ?? []).map((s) => [s.name, s.label]));
    const labelOf = (s: Structure) => (s.strategy === "custom" || s.strategy === "manual" ? s.label : names[s.strategy] ?? titleCase(s.strategy));
    return (closed.data ?? []).map((s) => fromStructure(s, labelOf(s)));
  }, [catalog.data, closed.data]);

  const reset = async () => {
    try {
      await api("/portfolio/paper/reset", "POST");
      toast.success("Paper account reset");
      await Promise.all([stats.mutate(), closed.mutate(), accounts.mutate()]);
    } catch (e) {
      toast.error("Not reset", { description: e instanceof Error ? e.message : String(e) });
      throw e;
    }
  };

  return (
    <>
      <PageHeader
        title="Performance"
        description={
          o ? (
            <>
              {start ? <>Realised balance <b className="num text-foreground">{usd(start + o.pnl)}</b> ({signedPct((100 * o.pnl) / start)} on {usd(start, 0)}) · </> : null}
              {o.trades} closed trades · max drawdown <b className="num text-foreground">{start ? pct((100 * o.max_drawdown) / start, 1) : usd(o.max_drawdown)}</b>
            </>
          ) : "Every closed trade after every fee."
        }
        actions={
          <Tabs value={broker} onValueChange={(v) => setBroker(v as Broker)}>
            <TabsList>
              <TabsTrigger value="paper">Paper</TabsTrigger>
              <TabsTrigger value="delta">Delta</TabsTrigger>
            </TabsList>
          </Tabs>
        }
      />

      <LoadError error={accounts.error ?? (raw && "error" in raw ? raw.error : undefined) ?? closed.error ?? stats.error} />
      {!accounts.data || closed.isLoading ? (
        <Loading rows={3} />
      ) : !raw ? (
        <Empty title={`${broker === "paper" ? "Paper" : "Delta"} is not active`}>
          Switch it on in <Link href="/settings" className="text-primary hover:underline">Settings</Link>.
        </Empty>
      ) : (
        <ResultsSection key={broker} trades={trades} tz={tz} onOpen={(t) => setDetail(t.id)} />
      )}

      {broker === "paper" && account && (
        <div className="flex justify-end">
          <Confirm
            title="Reset the paper account?"
            description="The whole paper trade history is deleted and the balance goes back to the starting balance from Settings. Refused while a paper position is open."
            confirmLabel="Reset"
            destructive
            onConfirm={reset}
            trigger={(openDialog) => (
              <Button variant="ghost" size="sm" onClick={openDialog} className="text-muted-foreground">
                <RotateCcw /> Reset paper account
              </Button>
            )}
          />
        </div>
      )}

      <PositionDetail id={detail} onClose={() => setDetail(null)} />
    </>
  );
}
