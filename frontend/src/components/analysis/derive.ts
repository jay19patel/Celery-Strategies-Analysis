// Closed trades, cut every way the results pages show them — the main account's (Performance) and each
// lab strategy's own account. Both are turned into one `Trade` first, so every view, chart and table is
// written once. Pure: trades in, numbers out, so each view is tested without a browser.

import type { LabTrade, Structure } from "@/lib/types";

export type Side = "long" | "short" | "credit" | "debit";

/** One trade, whichever account it is on. */
export interface Trade {
  id: string;
  strategy: string;
  label: string;
  underlying: string;
  side: Side | "neutral";
  opened_at: number;
  closed_at: number | null;
  qty: number;
  unit: "contracts" | "lots";
  /** the price in and out: the perpetual's fill, or the spot when an option structure opened and closed */
  entry: number | null;
  exit: number | null;
  pnl: number | null;
  /** % on what the trade tied up: the margin, or the lab trade's own measure */
  ret: number | null;
  /** the result in multiples of its risk, where it is known (the lab) */
  r: number | null;
  ended: string;
  tags: string[];
}

export function fromStructure(s: Structure, label: string): Trade {
  return {
    id: s.id, strategy: s.strategy, label, underlying: s.underlying, side: s.kind, opened_at: s.opened_at,
    closed_at: s.status === "closed" ? s.closed_at : null, qty: s.qty, unit: s.instrument === "perp" ? "contracts" : "lots",
    entry: s.entry_spot, exit: s.exit_spot, pnl: s.pnl, ret: returnPct(s), r: null, ended: s.close_reason,
    tags: s.source === "manual" ? ["manual"] : [],
  };
}

export function fromLab(t: LabTrade, label: string): Trade {
  const side: Trade["side"] = t.family === "options" ? (t.settle ? "credit" : "debit") : t.direction > 0 ? "long" : t.direction < 0 ? "short" : "neutral";
  return {
    id: t.id, strategy: t.strategy, label, underlying: t.underlying, side, opened_at: t.opened_at, closed_at: t.closed_at,
    qty: t.qty, unit: t.family === "perp" ? "contracts" : "lots", entry: t.entry, exit: t.exit_price, pnl: t.pnl,
    ret: t.pnl_pct, r: t.r, ended: t.exit_reason, tags: t.taken ? ["account took it"] : [],
  };
}

export interface Filters {
  strategies: string[]; // [] all
  symbols: string[];
  sides: Side[];
  days: number; // 0 all time
  day: string; // "" every day; else one YYYY-MM-DD, picked from the calendar or the chart
}

export interface Group {
  key: string;
  trades: number;
  wins: number;
  pnl: number;
  best: number;
  worst: number;
}

export interface Summary extends Group {
  winRate: number | null;
  profitFactor: number | null;
  avgWin: number | null;
  avgLoss: number | null;
  bestDay: { day: string; pnl: number } | null;
  worstDay: { day: string; pnl: number } | null;
  greenDays: number;
  redDays: number;
}

export const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

/** YYYY-MM-DD and the hour (0-23) and weekday (0 = Monday) of a unix time, in `tz`. */
export function when(ts: number, tz: string): { day: string; hour: number; weekday: number } {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-US", { timeZone: tz, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", weekday: "short" })
      .formatToParts(new Date(ts * 1000))
      .map((p) => [p.type, p.value]),
  );
  return { day: `${parts.year}-${parts.month}-${parts.day}`, hour: Number(parts.hour) % 24, weekday: WEEKDAYS.indexOf(parts.weekday) };
}

/** The closed trades the filters keep. */
export function filterTrades(rows: Trade[], f: Filters, tz: string, now = Date.now() / 1000): Trade[] {
  return rows.filter((t) =>
    t.closed_at != null && t.pnl != null
    && (!f.strategies.length || f.strategies.includes(t.strategy))
    && (!f.symbols.length || f.symbols.includes(t.underlying))
    && (!f.sides.length || f.sides.includes(t.side as Side))
    && (!f.days || t.closed_at >= now - f.days * 86_400)
    && (!f.day || when(t.closed_at, tz).day === f.day),
  );
}

function group(key: string, rows: Trade[]): Group {
  const pnls = rows.map((t) => t.pnl ?? 0);
  return {
    key,
    trades: rows.length,
    wins: pnls.filter((p) => p > 0).length,
    pnl: pnls.reduce((a, p) => a + p, 0),
    best: pnls.length ? Math.max(...pnls) : 0,
    worst: pnls.length ? Math.min(...pnls) : 0,
  };
}

/** Realised P&L per trading day (the day the trade closed), oldest first. */
export function daily(rows: Trade[], tz: string): Record<string, number> {
  const out: Record<string, number> = {};
  for (const t of [...rows].sort((a, b) => (a.closed_at ?? 0) - (b.closed_at ?? 0))) {
    const day = when(t.closed_at ?? 0, tz).day;
    out[day] = (out[day] ?? 0) + (t.pnl ?? 0);
  }
  return out;
}

export function summarise(rows: Trade[], tz: string): Summary {
  const g = group("all", rows);
  const wins = rows.map((t) => t.pnl ?? 0).filter((p) => p > 0);
  const losses = rows.map((t) => t.pnl ?? 0).filter((p) => p <= 0);
  const lost = -losses.reduce((a, p) => a + p, 0);
  const days = Object.entries(daily(rows, tz)).map(([day, pnl]) => ({ day, pnl }));
  const byPnl = [...days].sort((a, b) => b.pnl - a.pnl);
  return {
    ...g,
    winRate: g.trades ? (100 * g.wins) / g.trades : null,
    profitFactor: lost > 0 ? wins.reduce((a, p) => a + p, 0) / lost : null,
    avgWin: wins.length ? wins.reduce((a, p) => a + p, 0) / wins.length : null,
    avgLoss: losses.length ? losses.reduce((a, p) => a + p, 0) / losses.length : null,
    bestDay: byPnl[0] ?? null,
    worstDay: byPnl.length ? byPnl[byPnl.length - 1] : null,
    greenDays: days.filter((d) => d.pnl > 0).length,
    redDays: days.filter((d) => d.pnl < 0).length,
  };
}

/** Trades grouped by a key, the biggest P&L first. */
export function breakdown(rows: Trade[], keyOf: (t: Trade) => string): Group[] {
  const groups = new Map<string, Trade[]>();
  for (const t of rows) groups.set(keyOf(t), [...(groups.get(keyOf(t)) ?? []), t]);
  return [...groups.entries()].map(([k, v]) => group(k, v)).sort((a, b) => b.pnl - a.pnl);
}

/** The days of a month (YYYY-MM) laid out in Monday-first weeks; null pads the first and last week. */
export function monthGrid(month: string): (string | null)[] {
  const [y, m] = month.split("-").map(Number);
  const days = new Date(Date.UTC(y, m, 0)).getUTCDate();
  const lead = (new Date(Date.UTC(y, m - 1, 1)).getUTCDay() + 6) % 7;
  const cells: (string | null)[] = [...Array<null>(lead).fill(null), ...Array.from({ length: days }, (_, i) => `${month}-${String(i + 1).padStart(2, "0")}`)];
  while (cells.length % 7) cells.push(null);
  return cells;
}

export function shiftMonth(month: string, delta: number): string {
  const [y, m] = month.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1 + delta, 1)).toISOString().slice(0, 7);
}

/** A colour for a P&L against the largest one shown: green or red, stronger as it grows, light
 *  enough at its strongest for the amount written on it to read. */
export function heat(pnl: number | null, max: number): string {
  if (pnl === null || pnl === 0 || max <= 0) return "var(--muted)";
  const a = 0.12 + 0.43 * Math.min(1, Math.abs(pnl) / max);
  return `color-mix(in srgb, ${pnl > 0 ? "var(--profit)" : "var(--loss)"} ${Math.round(a * 100)}%, transparent)`;
}

/** The way out without its numbers: "take profit: +0.21 reached ..." -> "Take profit". */
export function reasonKind(reason: string): string {
  const r = reason.toLowerCase();
  if (r.startsWith("take profit")) return "Take profit";
  if (r.startsWith("stop loss")) return "Stop loss";
  if (r.startsWith("time exit")) return "Time exit";
  if (r.startsWith("settled")) return "Settled at expiry";
  if (r.startsWith("daily loss")) return "Daily loss limit";
  if (r.includes("kill switch")) return "Close all";
  if (r.includes("dashboard")) return "Manual close";
  if (r.startsWith("entry failed")) return "Entry failed";
  const head = reason.split(":")[0].trim();
  return head ? head[0].toUpperCase() + head.slice(1) : "Other";
}

export function holdSeconds(s: { opened_at: number; closed_at: number | null }): number | null {
  return s.closed_at ? s.closed_at - s.opened_at : null;
}

/** Return on the margin the structure tied up, %. */
export function returnPct(s: Structure): number | null {
  return s.pnl !== null && s.margin > 0 ? (100 * s.pnl) / s.margin : null;
}

/** A duration in seconds, the way a trader says it: 45m, 3h 10m, 2d 4h. */
export function duration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  const m = Math.round(seconds / 60);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h}h ${m % 60}m`;
  return `${Math.floor(h / 24)}d ${h % 24}h`;
}
