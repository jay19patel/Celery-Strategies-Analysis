"use client";

// Where one position leaves: its stop loss and target (a perpetual's as prices, an option structure's as
// the P&L at which the guard acts), what each would book, how far the price is from them now, a ladder
// that puts stop, entry, target and where the trade is on one line, and — once closed — which exit it left by.

import type { ReactNode } from "react";

import { Badge } from "@/components/ui/badge";
import { dateTime, hours, price, signed, signedPct } from "@/lib/format";
import type { Structure } from "@/lib/types";
import { cn } from "@/lib/utils";

type Hit = "stop" | "target" | null;

/** The exit a closed position left by, read from the reason the engine booked for it. */
const hitOf = (s: Structure): Hit =>
  /^(stop loss|trailing stop)/i.test(s.close_reason) ? "stop" : /^(target|take profit)/i.test(s.close_reason) ? "target" : null;

function Level({ title, tone, value, lines, hit }: { title: string; tone: "loss" | "profit" | "neutral"; value: ReactNode; lines: ReactNode[]; hit: boolean }) {
  return (
    <div className={cn("min-w-0 rounded-2xl border px-4 py-3", tone === "loss" ? "border-loss/30 bg-loss-soft" : tone === "profit" ? "border-profit/30 bg-profit-soft" : "bg-secondary/50")}>
      <div className="flex items-center justify-between gap-2">
        <span className={cn("text-[12px] font-semibold uppercase tracking-wide", tone === "loss" ? "text-loss" : tone === "profit" ? "text-profit" : "text-foreground")}>{title}</span>
        {hit && tone !== "neutral" && <Badge variant={tone}>exited here</Badge>}
      </div>
      <div className="num mt-1 text-[22px] font-semibold leading-tight">{value}</div>
      <ul className="mt-1.5 space-y-0.5 text-[12px] text-muted-foreground">
        {lines.map((line, i) => <li key={i}>{line}</li>)}
      </ul>
    </div>
  );
}

/** Stop, entry and target on one line, with where the trade is (or ended): the red part is the way to the stop,
 *  the green the way to the target. Values are prices for a perpetual and P&L for an option structure.
 *  `faint` levels are drawn dimmed: where a trailed stop started, or where trailing starts. */
function Ladder({ stop, stopName = "stop", entry, target, now, nowLabel, best, faint = [], fmt }: {
  stop: number | null; stopName?: string; entry: number; target: number | null; now: number | null; nowLabel: string; best?: number | null;
  faint?: [string, number][]; fmt: (v: number) => string;
}) {
  const all = [entry, ...(stop == null ? [] : [stop]), ...(target == null ? [] : [target]), ...(now == null ? [] : [now]), ...(best == null ? [] : [best]), ...faint.map(([, v]) => v)];
  const lo = Math.min(...all), hi = Math.max(...all);
  const pad = (hi - lo) * 0.1 || 1;
  const width = hi - lo + 2 * pad;
  const pos = (v: number) => (100 * (v - (lo - pad))) / width;
  const at = (v: number) => `${pos(v)}%`;
  const between = (a: number, b: number) => ({ left: at(Math.min(a, b)), width: `${(100 * Math.abs(b - a)) / width}%` });
  const marks: [string, number, string][] = [["entry", entry, "text-foreground"], ...faint.map(([name, v]): [string, number, string] => [name, v, "text-muted-foreground"])];
  if (stop != null) marks.push([stopName, stop, "text-loss"]);
  if (target != null) marks.push(["target", target, "text-profit"]);
  // A label too close to its left neighbour drops to a second row, so the two never print over each other.
  const row = new Map<string, number>();
  const last = [-Infinity, -Infinity];
  for (const [name, v] of [...marks].sort((a, b) => a[1] - b[1])) {
    const r = pos(v) - last[0] < 18 ? 1 : 0;
    row.set(name, r);
    last[r] = pos(v);
  }
  const twoRows = [...row.values()].includes(1);
  return (
    <div className={cn("px-3 pt-9", twoRows ? "pb-19" : "pb-10")} role="img" aria-label={`${marks.map(([name, v]) => `${name} ${fmt(v)}`).join(", ")}${now == null ? "" : `, ${nowLabel} ${fmt(now)}`}`}>
      <div className="relative h-2.5 rounded-full bg-secondary">
        {stop != null && <div className="absolute inset-y-0 rounded-full bg-loss/40" style={between(stop, entry)} />}
        {target != null && <div className="absolute inset-y-0 rounded-full bg-profit/40" style={between(entry, target)} />}
        {marks.map(([name, v, tone]) => (
          <div key={name} className={cn("absolute top-1/2 -translate-x-1/2 -translate-y-1/2", tone)} style={{ left: at(v) }}>
            <div className="h-5 w-0.5 rounded bg-current" />
            <div className={cn("absolute left-1/2 top-full -translate-x-1/2 whitespace-nowrap text-center text-[11px] leading-tight", row.get(name) ? "mt-9" : "mt-1")}>
              <div className="font-semibold uppercase tracking-wide">{name}</div>
              <div className="num">{fmt(v)}</div>
            </div>
          </div>
        ))}
        {best != null && (
          <div title={`best so far ${fmt(best)}`} className="absolute top-1/2 size-2.5 -translate-x-1/2 -translate-y-1/2 rotate-45 rounded-[2px] border-2 border-foreground/60 bg-background" style={{ left: at(best) }} />
        )}
        {now != null && (
          <div className="absolute top-1/2 -translate-x-1/2 -translate-y-1/2" style={{ left: at(now) }}>
            <div className="size-4 rounded-full border-[3px] border-background bg-primary shadow" />
            <div className="absolute bottom-full left-1/2 mb-1.5 -translate-x-1/2 whitespace-nowrap text-center text-[11px] leading-tight">
              <div className="font-semibold uppercase tracking-wide text-primary">{nowLabel}</div>
              <div className="num">{fmt(now)}</div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

/** A perpetual: its stop and target as prices. */
function Perp({ s, open }: { s: Structure; open: boolean }) {
  const leg = s.legs[0];
  const entry = s.entry_spot;
  const now = open ? leg?.mark ?? null : leg?.exit_price ?? s.exit_spot;
  const hit = open ? null : hitOf(s);
  const away = (level: number) => (open && now ? `${((100 * Math.abs(level - now)) / now).toFixed(2)}% from the mark now` : null);
  const trail = s.trail;
  if (entry == null || s.stop_price == null || s.target_price == null) return null;
  // Trailed: where the stop started; not yet: where trailing starts. Absent for a strategy that holds its own stop.
  const faint: [string, number][] = trail?.active
    ? trail.initial_stop != null ? [["initial stop", trail.initial_stop]] : []
    : trail?.start != null ? [["trail from", trail.start]] : [];
  return (
    <>
      <div className="grid gap-3 sm:grid-cols-2">
        <Level
          title={trail?.active ? "Trailing stop" : "Stop loss"} tone="loss" hit={hit === "stop"} value={price(s.stop_price)}
          lines={[
            `${signedPct(s.stop_pct)} from entry`,
            away(s.stop_price),
            s.stop_loss_usd != null && `books about ${signed(s.stop_loss_usd)} if it is hit, fees included`,
            trail?.active && `trailed up from ${price(trail.initial_stop)}${trail.locked_in_pct != null ? ` · locks in ${signedPct(trail.locked_in_pct)}` : ""}`,
            !trail?.active && trail?.start != null && `trails from ${price(trail.start)}, 1R in profit`,
          ].filter((x): x is string => !!x)}
        />
        <Level
          title="Target" tone="profit" hit={hit === "target"} value={price(s.target_price)}
          lines={[
            `${signedPct(s.target_pct)} from entry`,
            away(s.target_price),
            s.take_profit_usd != null && `books about ${signed(s.take_profit_usd)} if it is hit, fees included`,
          ].filter((x): x is string => !!x)}
        />
      </div>
      <Ladder
        stop={s.stop_price} stopName={trail?.active ? "trail stop" : "stop"} entry={entry} target={s.target_price} now={now}
        nowLabel={open ? "mark now" : "exit"} best={trail?.best} faint={faint} fmt={price}
      />
      <p className="text-[12.5px] text-muted-foreground">
        Stop and target are read on the perpetual&apos;s mark. {open ? `It also closes at the market by ${dateTime(s.expiry)} (${hours(s.hours_left)} left) if neither is reached.` : "Its time limit was " + dateTime(s.expiry) + "."}
      </p>
    </>
  );
}

/** An option structure: exits on its P&L (and, for a strategy that sets one, a time), or held to settlement. */
function Options({ s, open }: { s: Structure; open: boolean }) {
  const now = open ? s.live?.pnl ?? null : s.pnl;
  const hit = open ? null : hitOf(s);
  const stop = s.stop_loss_usd, target = s.take_profit_usd;
  if (s.held_to_settlement || (stop == null && target == null)) {
    return (
      <>
        <div className="rounded-2xl border bg-secondary/50 px-4 py-3 text-[13px] leading-relaxed">
          <span className="font-semibold">No stop loss or take profit.</span>{" "}
          Its worst case is capped ({s.max_loss == null ? "unbounded" : `−${s.max_loss.toFixed(2)}`}), so it is held to settlement on {s.expiry_label}
          {open ? ` (${hours(s.hours_left)} left)` : ""}.
        </div>
        {s.max_loss != null && s.max_profit != null && (
          <Ladder stop={-s.max_loss} entry={0} target={s.max_profit} now={now} nowLabel={open ? "P&L now" : "P&L"} fmt={(v) => signed(v)} />
        )}
      </>
    );
  }
  const side = s.kind === "credit" ? "credit received" : "premium paid";
  const priced = s.exit_prices;
  const timed = s.exit_at != null;
  const clock = [
    timed && `closed at the market at ${dateTime(s.exit_at)}${open ? ` (${hours(Math.max(0, s.hours_left - (s.expiry - (s.exit_at as number)) / 3600))} left)` : ""}, ahead of the ${s.expiry_label} expiry`,
    target == null && "no take profit: it leaves on the clock or at the stop",
  ].filter((x): x is string => !!x);
  return (
    <>
      <div className={cn("grid gap-3", clock.length ? "sm:grid-cols-3" : "sm:grid-cols-2")}>
        {stop != null && (
          <Level
            title="Stop loss" tone="loss" hit={hit === "stop"} value={`P&L ${signed(stop)}`}
            lines={[`${s.stop_loss_pct}% of the ${side}`, priced && `option premium ${price(priced.stop)}`, "must hold 3 checks in a row to fire"].filter((x): x is string => !!x)}
          />
        )}
        {target != null && (
          <Level
            title="Take profit" tone="profit" hit={hit === "target"} value={`P&L ${signed(target)}`}
            lines={[`${s.take_profit_pct}% of ${s.kind === "credit" ? "the maximum profit" : "the premium paid"}`, priced && `option premium ${price(priced.target)}`].filter((x): x is string => !!x)}
          />
        )}
        {clock.length > 0 && <Level title={timed ? "Exit time" : "No take profit"} tone="neutral" hit={false} value={timed ? dateTime(s.exit_at) : "—"} lines={clock} />}
      </div>
      <Ladder stop={stop} entry={0} target={target} now={now} nowLabel={open ? "P&L now" : "P&L"} fmt={(v) => signed(v)} />
      <p className="text-[12.5px] text-muted-foreground">
        P&amp;L is what closing would book, fees included. {timed ? "" : `It leaves at the take profit or the stop, otherwise by expiry, ${s.expiry_label}${open ? ` (${hours(s.hours_left)} left)` : ""}.`}
      </p>
    </>
  );
}

export function ExitLevels({ s }: { s: Structure }) {
  const open = s.status !== "closed" && s.status !== "failed";
  return <div className="space-y-3">{s.instrument === "perp" ? <Perp s={s} open={open} /> : <Options s={s} open={open} />}</div>;
}
