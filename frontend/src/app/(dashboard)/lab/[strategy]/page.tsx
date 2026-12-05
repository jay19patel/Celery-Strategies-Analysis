"use client";

// One lab strategy on its own paper account, shown exactly as the main account's Performance page:
// its balance in a line, then every closed trade cut any way, and any trade opens its detail.

import { useMemo, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { ArrowLeft } from "lucide-react";

import { fromLab } from "@/components/analysis/derive";
import { ResultsSection } from "@/components/analysis/section";
import { VERDICT } from "@/components/lab/shared";
import { LabTradeDetail } from "@/components/lab/trade-detail";
import { PageHeader } from "@/components/shared/page";
import { Empty, LoadError, Loading } from "@/components/shared/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { num, signed, signedPct, usd } from "@/lib/format";
import { useApi } from "@/lib/live";
import type { LabDetail, SettingsResponse, StrategiesResponse } from "@/lib/types";

export default function LabStrategyPage() {
  const name = decodeURIComponent(useParams<{ strategy: string }>().strategy);
  const [open, setOpen] = useState<string | null>(null);
  const { data, error, isLoading } = useApi<LabDetail>(`/lab/${encodeURIComponent(name)}?days=90`, { refreshInterval: 30_000 });
  const { data: info } = useApi<StrategiesResponse>("/strategies");
  const settings = useApi<SettingsResponse>("/settings");
  const tz = String(settings.data?.values.day_timezone ?? "Asia/Kolkata");
  const label = info?.strategies.find((s) => s.name === name)?.label ?? name;
  const rec = data?.record;
  const trades = useMemo(() => (data?.trades ?? []).map((t) => fromLab(t, label)), [data, label]);
  const verdict = rec ? VERDICT[rec.verdict] : null;

  return (
    <>
      <PageHeader
        title={label}
        description={
          rec ? (
            <>
              Its own paper account <b className="num text-foreground">{usd(rec.equity)}</b> ({signedPct(rec.return_pct)} on {usd(rec.start, 0)}) ·{" "}
              {rec.trades} closed{rec.open ? `, ${rec.open} open` : ""} · worst dip <b className="num text-foreground">{rec.max_drawdown_pct ? `${num(rec.max_drawdown_pct, 1)}%` : "—"}</b> ·{" "}
              {signed(rec.total_r)}R{rec.ci_low_r !== null && rec.ci_high_r !== null ? ` (95% range of a trade ${signed(rec.ci_low_r)}R to ${signed(rec.ci_high_r)}R)` : ""} ·{" "}
              the account sizes it at <b className="num text-foreground">{data?.sizing.scale === 0 ? "nothing" : `${(data?.sizing.scale ?? 1).toFixed(2)}× risk`}</b>
              {data?.sizing.why ? ` (${data.sizing.why})` : " (not measured either way yet)"}
            </>
          ) : "Every signal this strategy gave, on its own paper account."
        }
        actions={
          <>
            {verdict && <Badge variant={verdict.tone}>{verdict.text}</Badge>}
            <Button asChild variant="ghost" size="sm"><Link href="/lab"><ArrowLeft /> Strategy Lab</Link></Button>
          </>
        }
      />
      <LoadError error={error} />
      {isLoading && !data && <Loading rows={6} />}
      {data && !rec && <Empty title="No trades yet">Every signal this strategy gives is traded here.</Empty>}
      {rec && <ResultsSection trades={trades} tz={tz} onOpen={(t) => setOpen(t.id)} />}
      <LabTradeDetail trade={data?.trades.find((t) => t.id === open) ?? null} label={() => label} onClose={() => setOpen(null)} />
    </>
  );
}
