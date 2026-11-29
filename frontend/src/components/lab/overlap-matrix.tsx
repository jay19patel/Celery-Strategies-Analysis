"use client";

import { num, signed, usd } from "@/lib/format";
import type { LabPair, LabStrategy } from "@/lib/types";

const rate = (wins: number, trades: number) => (trades ? `${num((100 * wins) / trades, 0)}%` : "—");

/** Read across a row: that strategy against each other one, on the trades where both held the same
 *  coin at once. Each row says the strategy's account now and its win rate; a cell is how much more the
 *  row made than the column on the trades they shared (green the row, red the column) and each one's
 *  win rate on them. Everything is on the page: nothing hides behind a hover. */
export function OverlapMatrix({ pairs, strategies, label }: { pairs: LabPair[]; strategies: LabStrategy[]; label: (name: string) => string }) {
  const present = new Set(pairs.flatMap((p) => [p.a, p.b]));
  const names = strategies.map((s) => s.strategy).filter((n) => present.has(n));
  const record = Object.fromEntries(strategies.map((s) => [s.strategy, s]));
  const byKey = new Map(pairs.map((p) => [`${p.a}|${p.b}`, p]));
  const pair = (x: string, y: string) => byKey.get(x < y ? `${x}|${y}` : `${y}|${x}`);
  const widest = Math.max(1, ...pairs.map((p) => Math.abs(p.a_pnl - p.b_pnl)));

  return (
    <div className="space-y-3">
      <div className="overflow-x-auto">
        <table className="border-separate border-spacing-0.5 text-xs">
          <thead>
            <tr>
              <th className="sticky left-0 z-10 bg-card" />
              {names.map((c) => (
                <th key={c} className="h-28 w-24 align-bottom font-normal text-muted-foreground">
                  <span className="inline-block max-h-28 truncate [writing-mode:vertical-rl] rotate-180" title={label(c)}>{label(c)}</span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {names.map((r) => (
              <tr key={r}>
                <th className="sticky left-0 z-10 w-44 max-w-44 bg-card pr-2 text-left align-middle font-normal">
                  <div className="truncate text-[12.5px] font-medium" title={label(r)}>{label(r)}</div>
                  <div className="num text-[11px] text-muted-foreground">
                    {usd(record[r]?.equity ?? 0)} · won {record[r]?.win_rate == null ? "—" : `${num(record[r].win_rate ?? 0, 0)}%`}
                  </div>
                </th>
                {names.map((c) => {
                  if (r === c) return <td key={c} className="h-14 w-24 min-w-24 rounded-md bg-secondary/50" />;
                  const p = pair(r, c);
                  if (!p) return <td key={c} className="h-14 w-24 min-w-24 rounded-md text-center text-muted-foreground/50">·</td>;
                  const rowIsA = p.a === r;
                  const gap = rowIsA ? p.a_pnl - p.b_pnl : p.b_pnl - p.a_pnl;
                  const strength = Math.abs(gap) < 0.005 ? 0 : Math.round(12 + 48 * Math.min(1, Math.abs(gap) / widest));
                  const background = strength
                    ? `color-mix(in srgb, var(${gap > 0 ? "--profit" : "--loss"}) ${strength}%, transparent)`
                    : "var(--secondary)";
                  return (
                    <td key={c} className="h-14 w-24 min-w-24 rounded-md px-1 text-center leading-tight" style={{ background }}>
                      <div className="num text-[12.5px] font-semibold">{signed(gap, 0)}</div>
                      <div className="num text-[10px] text-muted-foreground">
                        won {rowIsA ? rate(p.a_wins, p.a_trades) : rate(p.b_wins, p.b_trades)} vs {rowIsA ? rate(p.b_wins, p.b_trades) : rate(p.a_wins, p.a_trades)}
                      </div>
                      <div className="text-[10px] text-muted-foreground">{p.overlaps}× together</div>
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-muted-foreground">
        <span className="flex items-center gap-1.5">
          <span className="inline-block size-3 rounded" style={{ background: "color-mix(in srgb, var(--profit) 50%, transparent)" }} /> row strategy made more money
        </span>
        <span className="flex items-center gap-1.5">
          <span className="inline-block size-3 rounded" style={{ background: "color-mix(in srgb, var(--loss) 50%, transparent)" }} /> column strategy made more
        </span>
        <span className="flex items-center gap-1.5"><span className="inline-block size-3 rounded bg-secondary" /> even</span>
        <span>The big number is the gap in $; under it, the row&apos;s win rate vs the column&apos;s on those trades.</span>
      </div>
    </div>
  );
}
