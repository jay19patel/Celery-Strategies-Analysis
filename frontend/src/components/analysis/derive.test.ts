import { describe, expect, it } from "vitest";

import { breakdown, daily, filterTrades, fromLab, fromStructure, monthGrid, shiftMonth, summarise, when, type Trade } from "@/components/analysis/derive";
import type { LabTrade, Structure } from "@/lib/types";

// 2026-11-02 is a Monday. 10:00 UTC is 15:30 in Asia/Kolkata.
const MON_10 = Date.UTC(2026, 10, 2, 10) / 1000;
const t = (over: Partial<Trade>): Trade => ({
  id: Math.random().toString(), strategy: "iron_condor", label: "Iron Condor", underlying: "BTC", side: "credit", opened_at: MON_10 - 3600,
  closed_at: MON_10, qty: 1, unit: "lots", entry: null, exit: null, pnl: 1, ret: null, r: null, ended: "", tags: [], ...over,
});

const rows = [
  t({ pnl: 10 }),
  t({ pnl: -4, strategy: "trend_4h_short", side: "short", underlying: "ETH", closed_at: MON_10 + 86_400 }),
  t({ pnl: -6, closed_at: MON_10 + 2 * 86_400 }),
];
const ALL = { strategies: [], symbols: [], sides: [], days: 0, day: "" };

describe("analysis", () => {
  it("reads days and hours in the trading timezone", () => {
    expect(when(MON_10, "Asia/Kolkata")).toEqual({ day: "2026-11-02", hour: 15, weekday: 0 });
    expect(when(Date.UTC(2026, 10, 2, 20) / 1000, "Asia/Kolkata").day).toBe("2026-11-03"); // past midnight IST
  });

  it("filters by strategy, symbol, side, range and a picked day, and leaves open trades out", () => {
    const f = ALL;
    expect(filterTrades(rows, f, "UTC")).toHaveLength(3);
    expect(filterTrades(rows, { ...f, sides: ["short"] }, "UTC").map((s) => s.pnl)).toEqual([-4]);
    expect(filterTrades(rows, { ...f, symbols: ["BTC"], strategies: ["iron_condor"] }, "UTC")).toHaveLength(2);
    expect(filterTrades(rows, { ...f, days: 1 }, "UTC", MON_10 + 2 * 86_400 + 60)).toHaveLength(1);
    expect(filterTrades(rows, { ...f, day: "2026-11-03" }, "UTC").map((s) => s.pnl)).toEqual([-4]);
    expect(filterTrades([t({ closed_at: null, pnl: null })], f, "UTC")).toHaveLength(0);
  });

  it("turns a main-account structure and a lab trade into the same trade", () => {
    const s = { id: "s", status: "closed", strategy: "iron_condor", underlying: "BTC", kind: "credit", instrument: "options", qty: 2, pnl: 4,
      margin: 40, opened_at: 1, closed_at: 2, entry_spot: 80_000, exit_spot: 80_500, close_reason: "settled at expiry", source: "manual" } as Structure;
    expect(fromStructure(s, "Iron Condor")).toMatchObject({ side: "credit", unit: "lots", ret: 10, r: null, entry: 80_000, tags: ["manual"] });
    const lab = { id: "l", strategy: "x", family: "perp", underlying: "ETH", direction: -1, status: "closed", opened_at: 1, closed_at: 2, qty: 3,
      entry: 100, exit_price: 98, pnl: 6, pnl_pct: 2, r: 2, exit_reason: "target", taken: true, settle: false } as LabTrade;
    expect(fromLab(lab, "X")).toMatchObject({ side: "short", unit: "contracts", entry: 100, exit: 98, r: 2, ended: "target", tags: ["account took it"] });
    expect(fromLab({ ...lab, family: "options", settle: true }, "X").side).toBe("credit");
  });

  it("summarises, names the best and worst day, and breaks down by a key", () => {
    const s = summarise(rows, "UTC");
    expect(s.pnl).toBe(0);
    expect(s.winRate).toBeCloseTo(100 / 3);
    expect(s.profitFactor).toBe(1);
    expect(s.bestDay).toEqual({ day: "2026-11-02", pnl: 10 });
    expect(s.worstDay).toEqual({ day: "2026-11-04", pnl: -6 });
    expect([s.greenDays, s.redDays]).toEqual([1, 2]);
    expect(breakdown(rows, (r) => r.strategy).map((g) => [g.key, g.pnl])).toEqual([["iron_condor", 4], ["trend_4h_short", -4]]);
    expect(daily(rows, "UTC")).toEqual({ "2026-11-02": 10, "2026-11-03": -4, "2026-11-04": -6 });
  });

  it("lays out a month in Monday-first weeks and steps across years", () => {
    const cells = monthGrid("2026-11"); // 1 Nov 2026 is a Sunday
    expect(cells.slice(0, 7)).toEqual([null, null, null, null, null, null, "2026-11-01"]);
    expect(cells.length % 7).toBe(0);
    expect(cells.filter(Boolean)).toHaveLength(30);
    expect(shiftMonth("2026-12", 1)).toBe("2027-01");
    expect(shiftMonth("2026-01", -1)).toBe("2025-12");
  });
});
