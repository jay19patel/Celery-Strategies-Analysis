"use client";

// One lab trade the way a position opens on the main account: why the strategy gave the signal, why it
// closed, its numbers, its legs, and what the real account did with the same signal.

import type { ReactNode } from "react";

import { DIRECTION, R } from "@/components/lab/shared";
import { duration } from "@/components/performance/derive";
import { Pnl } from "@/components/shared/money";
import { Badge } from "@/components/ui/badge";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { dateTime, num, price, signed, signedPct, usd } from "@/lib/format";
import type { LabTradeFull } from "@/lib/types";
import { cn } from "@/lib/utils";

function Fact({ label, children, className }: { label: string; children: ReactNode; className?: string }) {
  return (
    <div className="min-w-0 rounded-xl bg-secondary/60 px-3 py-2">
      <div className="text-[11px] text-muted-foreground">{label}</div>
      <div className={cn("num mt-0.5 text-[13px] font-medium leading-snug", className)}>{children}</div>
    </div>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-2">
      <h3 className="text-[12px] font-semibold uppercase tracking-wide text-muted-foreground">{title}</h3>
      {children}
    </section>
  );
}

function facts(t: LabTradeFull): [string, ReactNode, string?][] {
  const open = t.status === "open";
  const held = (t.closed_at ?? Date.now() / 1000) - t.opened_at;
  const common: [string, ReactNode, string?][] = [
    ["Opened", dateTime(t.opened_at)],
    [open ? "Still open" : "Closed", open ? "—" : dateTime(t.closed_at)],
    ["Held", duration(held)],
    ["Size", `${num(t.qty, 0)} ${t.family === "perp" ? "contracts" : "lots"}`],
    ["1R in money", usd(t.risk_cash, 2)],
    ["Margin held", usd(t.margin, 2)],
  ];
  const kind: [string, ReactNode, string?][] = t.family === "perp"
    ? [
        ["Entry → exit", `${price(t.entry)} → ${open ? "open" : price(t.exit_price)}`],
        ["Stop", `${price(t.initial_stop)}${t.stop !== null && t.stop !== t.initial_stop ? ` → ${price(t.stop)} trailed` : ""}`, "text-loss"],
        ["Target", price(t.target), "text-profit"],
        ["Return on size", t.pnl_pct === null ? "—" : `${signedPct(t.pnl_pct)}`, t.pnl_pct === null ? undefined : t.pnl_pct >= 0 ? "text-profit" : "text-loss"],
      ]
    : [
        ["Worst case / lot", usd(t.worst_case ?? 0, 2), "text-loss"],
        ["Exits", t.settle ? "held to settlement" : "take profit on a debit"],
        ["Expiry", dateTime(t.expiry)],
        ["Return on worst case", t.pnl_pct === null ? "—" : `${signedPct(t.pnl_pct)}`, t.pnl_pct === null ? undefined : t.pnl_pct >= 0 ? "text-profit" : "text-loss"],
      ];
  return [...common, ...kind, ["Account after", t.equity_after === undefined ? "—" : usd(t.equity_after, 2)]];
}

export function LabTradeDetail({ trade, label, onClose }: { trade: LabTradeFull | null; label: (name: string) => string; onClose: () => void }) {
  const t = trade;
  return (
    <Dialog open={!!t} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90vh] gap-5 overflow-y-auto sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle className="flex flex-wrap items-center gap-2 pr-6 text-[17px]">
            {t ? label(t.strategy) : "Trade"}
            {t && <span className="num text-[13px] font-normal text-muted-foreground">{t.underlying}</span>}
          </DialogTitle>
          <DialogDescription asChild>
            <div className="flex flex-wrap items-center gap-1.5">
              {t && (
                <>
                  <Badge variant={t.status === "open" ? "primary" : "default"}>{t.status}</Badge>
                  <Badge variant={DIRECTION[t.direction].tone}>{DIRECTION[t.direction].text}</Badge>
                  <Badge variant="outline">{t.family === "perp" ? "perpetual" : "options"}</Badge>
                  <Badge variant={t.taken ? "profit" : "outline"}>{t.taken ? "the account took it too" : "only in the lab"}</Badge>
                </>
              )}
            </div>
          </DialogDescription>
        </DialogHeader>

        {t && (
          <>
            <div className="flex flex-wrap items-end justify-between gap-x-8 gap-y-2">
              <div>
                <div className="text-[12px] text-muted-foreground">{t.status === "open" ? "Not closed yet" : "Result on its own account, after costs"}</div>
                <div className="flex items-baseline gap-3">
                  <Pnl value={t.pnl} digits={2} className="text-[26px]" />
                  <R v={t.r} className="text-[15px]" />
                </div>
              </div>
            </div>

            <Section title="Why">
              <div className="space-y-1.5 text-[13px] leading-relaxed">
                <p><span className="text-muted-foreground">Signal: </span>{t.reason || "—"}</p>
                {t.exit_reason && <p><span className="text-muted-foreground">Closed: </span>{t.exit_reason}</p>}
                <p><span className="text-muted-foreground">The account: </span>{t.taken ? "took the same signal" : t.note || "did not take it"}</p>
              </div>
            </Section>

            <Section title="Numbers">
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                {facts(t).map(([name, value, cls]) => (
                  <Fact key={name} label={name} className={cls}>{value}</Fact>
                ))}
              </div>
            </Section>

            {t.family === "options" && t.legs && (
              <Section title={`Legs (${t.legs.length})`}>
                <div className="overflow-x-auto rounded-xl border">
                  <table className="w-full text-[12.5px] [&_td]:whitespace-nowrap [&_td]:px-3 [&_td]:py-2 [&_th]:px-3 [&_th]:py-2 [&_th]:text-left [&_th]:font-medium [&_th]:text-muted-foreground">
                    <thead className="bg-secondary/60">
                      <tr><th>Side</th><th>Contract</th><th className="text-right">Strike</th><th className="text-right">Price in</th></tr>
                    </thead>
                    <tbody>
                      {t.legs.map((l) => (
                        <tr key={l.symbol} className="border-t">
                          <td className={cn("font-semibold uppercase", l.side === "buy" ? "text-profit" : "text-loss")}>{l.side} {l.size}</td>
                          <td className="num">{l.symbol}</td>
                          <td className="num text-right">{price(l.strike)}</td>
                          <td className="num text-right">{price(l.price)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Section>
            )}

            <p className="num break-all text-[11px] text-muted-foreground">
              {t.id}{t.fees ? ` · fees ${usd(t.fees, 4)} a lot` : ""}{t.pnl !== null ? ` · ${signed(t.pnl)} on ${usd(t.risk_cash, 2)} of risk` : ""}
            </p>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
