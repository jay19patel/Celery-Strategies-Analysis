"use client";

// A small, plain strip under the candles: the trade's P&L as one line, the most it can make and lose (its
// max profit and max loss) as dashed lines, and where it is now. No axes, no grid.

import { dateTime, signed } from "@/lib/format";
import type { TradeTrack } from "@/lib/types";

/** `tall` when it is the trade's only chart (an option structure has no one price to draw candles of): taller, with its start and end. */
export function PnlStrip({ track, maxProfit, maxLoss, tall = false, open = false }: {
  track: TradeTrack; maxProfit: number | null; maxLoss: number | null; tall?: boolean; open?: boolean;
}) {
  const { candles, stats } = track;
  if (!candles.length || !stats) return null;
  const top = Math.max(0, maxProfit ?? 0, ...candles.map((c) => c.pnl));
  const bottom = Math.min(0, maxLoss == null ? 0 : -maxLoss, ...candles.map((c) => c.pnl));
  const pad = (top - bottom) * 0.18 || 1;
  const hi = top + pad, lo = bottom - pad;
  const y = (v: number) => (100 * (hi - v)) / (hi - lo);
  const t0 = candles[0].t, t1 = candles[candles.length - 1].t;
  const x = (t: number) => (t1 > t0 ? (100 * (t - t0)) / (t1 - t0) : 50);
  const line = candles.map((c) => `${x(c.t)},${y(c.pnl)}`).join(" ");
  const last = candles[candles.length - 1];
  return (
    <div role="img" aria-label={`P&L now ${signed(last.pnl)}`}>
      <div className={tall ? "relative mx-2 h-44" : "relative mx-2 h-24"}>
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="absolute inset-0 size-full overflow-visible">
          <line x1="0" x2="100" y1={y(0)} y2={y(0)} className="stroke-border" strokeWidth="1" vectorEffect="non-scaling-stroke" />
          {maxProfit != null && <line x1="0" x2="100" y1={y(maxProfit)} y2={y(maxProfit)} className="stroke-profit" strokeWidth="1" strokeDasharray="4 3" vectorEffect="non-scaling-stroke" />}
          {maxLoss != null && <line x1="0" x2="100" y1={y(-maxLoss)} y2={y(-maxLoss)} className="stroke-loss" strokeWidth="1" strokeDasharray="4 3" vectorEffect="non-scaling-stroke" />}
          <polyline points={line} fill="none" className="stroke-foreground/70" strokeWidth="1.75" strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
        </svg>
        {maxProfit != null && (
          <span className="num absolute right-0 -translate-y-full whitespace-nowrap text-[11px] text-profit" style={{ top: `${y(maxProfit)}%` }}>max profit {signed(maxProfit)}</span>
        )}
        {maxLoss != null && (
          <span className="num absolute right-0 whitespace-nowrap text-[11px] text-loss" style={{ top: `${y(-maxLoss)}%` }}>max loss {signed(-maxLoss)}</span>
        )}
        <i className="absolute size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-background bg-primary" style={{ left: `${x(last.t)}%`, top: `${y(last.pnl)}%` }} title={`now ${signed(last.pnl)}`} />
      </div>
      {tall && (
        <div className="num mx-2 mt-2 flex justify-between text-[11px] text-muted-foreground">
          <span>{dateTime(t0)}</span>
          <span>{open ? "now" : dateTime(t1)}</span>
        </div>
      )}
    </div>
  );
}
