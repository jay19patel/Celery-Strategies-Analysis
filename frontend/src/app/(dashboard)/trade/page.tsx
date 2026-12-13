"use client";

import { useMemo, useState } from "react";
import useSWR from "swr";
import { Grid3x3, Loader2, Ticket } from "lucide-react";

import { ChainTable, type PickedLeg } from "@/components/desk/chain-table";
import { DirectPerpPanel } from "@/components/desk/direct-perp-panel";
import { ExpiryPicker, MarketStats } from "@/components/desk/market-bar";
import { OrderPanel } from "@/components/desk/order-panel";
import { PreviewPanel } from "@/components/desk/preview-panel";
import { StrategyPicker, type TicketParams } from "@/components/desk/strategy-picker";
import { PageHeader } from "@/components/shared/page";
import { Empty, LoadError, Loading } from "@/components/shared/states";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api } from "@/lib/api";
import { useApi } from "@/lib/live";
import type { Accounts, Overview, Preview, SettingsResponse, Side, StrategiesResponse } from "@/lib/types";

export default function TradePage() {
  const { data: settings } = useApi<SettingsResponse>("/settings");
  const underlyings = settings?.values.underlyings ?? ["BTC"];
  const [chosenUnderlying, setUnderlying] = useState<string | null>(null);
  // The one chosen while it is still enabled, else the first enabled one: never a disabled market.
  const underlying = chosenUnderlying && underlyings.includes(chosenUnderlying) ? chosenUnderlying : underlyings[0];
  const [chosenExpiry, setExpiry] = useState<number | null>(null);
  // A ticket starts from each strategy's configured params; `overrides` holds only what was typed here.
  const [params, setParams] = useState<TicketParams>({ strategy: "", qty: 1, overrides: {}, legs: [] });

  const { data: overview, error: overviewError } = useApi<Overview>(`/market/overview?underlying=${underlying}`, { refreshInterval: 15_000 });
  const { data: catalog } = useApi<StrategiesResponse>("/strategies");
  const strategies = catalog?.strategies.filter((s) => s.family === "options");
  const strategy = params.strategy || strategies?.[0]?.name || "custom";
  const { data: accounts } = useApi<Accounts>("/portfolio/accounts");

  // The chosen expiry while it is still listed; once it settles (or before one is chosen), the default.
  const expiry = overview ? (overview.expiries.some((e) => e.expiry === chosenExpiry) ? chosenExpiry : overview.default_expiry) : null;

  const body = useMemo(() => {
    if (!expiry) return null;
    if (strategy === "custom") {
      if (!params.legs.length) return null;
      return { underlying, strategy: "custom", legs: params.legs, qty: params.qty };
    }
    return { underlying, strategy, expiry, qty: params.qty, params: params.overrides };
  }, [underlying, expiry, strategy, params.legs, params.qty, params.overrides]);

  const preview = useSWR<Preview>(body ? ["/strategies/preview", JSON.stringify(body)] : null, ([path, b]: [string, string]) => api<Preview>(path, "POST", JSON.parse(b)), {
    refreshInterval: 15_000,
    keepPreviousData: true,
    shouldRetryOnError: false,
  });

  const picked = useMemo(() => {
    const legs = strategy === "custom" ? params.legs : (preview.data?.plan.legs ?? []);
    return new Map<string, Side>(legs.map((l) => [l.symbol, l.side]));
  }, [strategy, params.legs, preview.data]);

  const pick = (symbol: string, side: Side) => {
    setParams((p) => {
      const base: PickedLeg[] = strategy === "custom" ? p.legs : (preview.data?.plan.legs.map((l) => ({ symbol: l.symbol, side: l.side, ratio: l.ratio })) ?? []);
      const existing = base.find((l) => l.symbol === symbol);
      const legs = existing
        ? existing.side === side
          ? base.filter((l) => l.symbol !== symbol)
          : base.map((l) => (l.symbol === symbol ? { ...l, side } : l))
        : [...base, { symbol, side, ratio: 1 }].slice(0, 6);
      return { ...p, strategy: "custom", legs };
    });
  };

  return (
    <>
      <PageHeader title="Trade" description="Place a manual trade on paper or Delta: an option structure from the live chain, or a position on the perpetual." />
      <div className="flex flex-wrap items-center gap-3">
        {underlyings.length > 1 && (
          <Tabs value={underlying} onValueChange={(v) => { setUnderlying(v); setExpiry(null); setParams((p) => ({ ...p, legs: [] })); }}>
            <TabsList>
              {underlyings.map((u) => (
                <TabsTrigger key={u} value={u}>{u}</TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
        )}
        {overview && expiry && <ExpiryPicker overview={overview} expiry={expiry} onChange={(e) => { setExpiry(e); setParams((p) => ({ ...p, legs: [] })); }} />}
      </div>

      <LoadError error={overviewError} />
      {!overview && !overviewError && <Loading rows={2} />}
      {overview && expiry && <MarketStats overview={overview} expiry={expiry} />}

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_340px]">
        <div className="min-w-0">
          <Card>
            <CardHeader>
              <CardTitle>
                <Ticket className="size-4 text-primary" /> Strategy builder
              </CardTitle>
              {preview.isValidating && <Loader2 className="size-4 animate-spin text-slate-400" />}
            </CardHeader>
            <CardContent className="space-y-5">
              {strategies && <StrategyPicker strategies={strategies} params={{ ...params, strategy }} onChange={(c) => setParams((p) => ({ ...p, ...c }))} />}
              <LoadError error={preview.error} />
              {!body && strategy === "custom" && <Empty title="No legs yet">Pick contracts from the option chain below.</Empty>}
              {preview.data && body && (
                <>
                  <PreviewPanel preview={preview.data} />
                  <div className="border-t pt-4">
                    <OrderPanel preview={preview.data} brokers={accounts?.brokers ?? []} onQty={(qty) => setParams((p) => ({ ...p, qty }))} />
                  </div>
                </>
              )}
            </CardContent>
          </Card>
        </div>

        <DirectPerpPanel underlying={underlying} />
      </div>

      <Card>
        <CardHeader>
          <CardTitle>
            <Grid3x3 className="size-4 text-primary" /> Option chain
          </CardTitle>
          <span className="text-[11.5px] text-muted-foreground">click a bid to sell, an ask to buy</span>
        </CardHeader>
        {expiry && <ChainTable underlying={underlying} expiry={expiry} picked={picked} onPick={pick} />}
      </Card>
    </>
  );
}
