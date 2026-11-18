"use client";

import { R } from "@/components/lab/shared";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import type { LabPair } from "@/lib/types";

/** Read across a row: that strategy against each other one, on the trades where both held the same
 *  coin and pointed opposite ways. "4–1" is the row right four times, the column once. Green leans
 *  to the row, red to the column, grey is a tie or never opposite. */
export function OverlapMatrix({ pairs, order, label }: { pairs: LabPair[]; order: string[]; label: (name: string) => string }) {
  const present = new Set(pairs.flatMap((p) => [p.a, p.b]));
  const names = order.filter((n) => present.has(n));
  const byKey = new Map(pairs.map((p) => [`${p.a}|${p.b}`, p]));
  const pair = (x: string, y: string) => byKey.get(x < y ? `${x}|${y}` : `${y}|${x}`);

  return (
    <div className="space-y-3">
      <div className="overflow-x-auto">
        <table className="border-separate border-spacing-0.5 text-xs">
          <thead>
            <tr>
              <th className="sticky left-0 z-10 bg-card" />
              {names.map((c) => (
                <th key={c} className="h-28 w-14 align-bottom font-normal text-muted-foreground">
                  <span className="inline-block max-h-28 truncate [writing-mode:vertical-rl] rotate-180" title={label(c)}>{label(c)}</span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {names.map((r) => (
              <tr key={r}>
                <th className="sticky left-0 z-10 max-w-40 truncate bg-card pr-2 text-left font-medium" title={label(r)}>{label(r)}</th>
                {names.map((c) => {
                  if (r === c) return <td key={c} className="h-12 w-14 min-w-14 rounded-md bg-secondary/50" />;
                  const p = pair(r, c);
                  if (!p) return <td key={c} className="h-12 w-14 min-w-14 rounded-md text-center text-muted-foreground/50">·</td>;
                  const rowIsA = p.a === r;
                  const won = rowIsA ? p.a_won : p.b_won;
                  const lost = rowIsA ? p.b_won : p.a_won;
                  const decided = won + lost;
                  const lean = decided ? (won - lost) / decided : 0;
                  const strength = lean ? Math.round(12 + 48 * Math.abs(lean)) : 0;  // a tie leans nowhere: grey
                  const background = strength
                    ? `color-mix(in srgb, var(${lean > 0 ? "--profit" : "--loss"}) ${strength}%, transparent)`
                    : "var(--secondary)";
                  return (
                    <Tooltip key={c}>
                      <TooltipTrigger asChild>
                        <td className="h-12 w-14 min-w-14 cursor-default rounded-md text-center leading-tight" style={{ background }}>
                          {p.opposite ? (
                            <>
                              <div className="num text-[13px] font-semibold">{won}–{lost}</div>
                              <div className="text-[10px] text-muted-foreground">{p.opposite} opp</div>
                            </>
                          ) : (
                            <>
                              <div className="num text-[12px] text-muted-foreground">{p.overlaps}×</div>
                              <div className="text-[10px] text-muted-foreground">no opp</div>
                            </>
                          )}
                        </td>
                      </TooltipTrigger>
                      <TooltipContent>
                        <div className="font-semibold">{label(r)} vs {label(c)}</div>
                        <div>Held the same coin together {p.overlaps}×: {p.same} same way, {p.opposite} opposite{p.neutral ? `, ${p.neutral} with a neutral one` : ""}.</div>
                        {p.opposite > 0 && (
                          <div>
                            When opposite: {label(r)} right {won}×, {label(c)} right {lost}×{p.both_lost ? `, both lost ${p.both_lost}×` : ""}{p.both_won ? `, both won ${p.both_won}×` : ""}.
                            {" "}R on those: <R v={rowIsA ? p.a_r : p.b_r} className="text-inherit" /> vs <R v={rowIsA ? p.b_r : p.a_r} className="text-inherit" />.
                          </div>
                        )}
                      </TooltipContent>
                    </Tooltip>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-muted-foreground">
        <span className="flex items-center gap-1.5">
          <span className="inline-block size-3 rounded" style={{ background: "color-mix(in srgb, var(--profit) 50%, transparent)" }} /> row strategy was right more often
        </span>
        <span className="flex items-center gap-1.5">
          <span className="inline-block size-3 rounded" style={{ background: "color-mix(in srgb, var(--loss) 50%, transparent)" }} /> column strategy was right more often
        </span>
        <span className="flex items-center gap-1.5"><span className="inline-block size-3 rounded bg-secondary" /> tie, or never opposite</span>
        <span>Hover a cell for the full story.</span>
      </div>
    </div>
  );
}
