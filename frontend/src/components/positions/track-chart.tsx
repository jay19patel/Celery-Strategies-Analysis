"use client";

// A trade's track, from the fill that opened it to the fill that closed it (or to now, while it is open,
// refreshed every 5 seconds): for a perpetual its 5-minute candles with a small P&L strip beneath; for an
// option structure, which has no single price to draw candles of, the P&L alone. Either way, how high the
// P&L went, how low and when. The numbers come from the engine's own readings of the position
// (`backend/app/trading/track.py`), so they are what closing would have booked, fees included.

import { useEffect, useRef } from "react";
import {
  type AutoscaleInfo,
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  LineStyle,
  TickMarkType,
  createChart,
  createSeriesMarkers,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";

import { PnlStrip } from "@/components/positions/pnl-strip";
import { Stat } from "@/components/shared/stat";
import { LoadError, Loading } from "@/components/shared/states";
import { dateTime, signed } from "@/lib/format";
import { CHART_FONT, useChartTheme } from "@/lib/theme";
import { useApi } from "@/lib/live";
import type { Structure, TrackPoint, TradeTrack } from "@/lib/types";
import { cn } from "@/lib/utils";

const local = (ts: number, o: Intl.DateTimeFormatOptions) => new Date(ts * 1000).toLocaleString("en-GB", o);

/** "+1.20 · +0.4R" under a figure, with when it was when that is known. */
const detail = (p: TrackPoint) => [p.r != null ? `${p.r > 0 ? "+" : ""}${p.r}R` : "", p.at ? dateTime(p.at) : ""].filter(Boolean).join(" · ");

const tone = (v: number) => (v > 0 ? "text-profit" : v < 0 ? "text-loss" : undefined);

/** An autoscale that also takes in `values` (a stop or target far from the candles would otherwise sit off screen). */
const reach = (values: number[]) => (base: () => AutoscaleInfo | null): AutoscaleInfo | null => {
  const r = base();
  const range = r?.priceRange;
  if (!r || !range || !values.length) return r;
  return { ...r, priceRange: { minValue: Math.min(range.minValue, ...values), maxValue: Math.max(range.maxValue, ...values) } };
};

type Chart = {
  api: IChartApi;
  candles: ISeriesApi<"Candlestick">;
  marks: ISeriesMarkersPluginApi<Time>;
  lines: IPriceLine[];
};

export function TrackChart({ s }: { s: Structure }) {
  const open = s.status !== "closed" && s.status !== "failed";
  const { data, error } = useApi<TradeTrack>(`/trading/structures/${s.id}/track`, { refreshInterval: open ? 5_000 : 0 });
  const theme = useChartTheme();
  const box = useRef<HTMLDivElement>(null);
  const chart = useRef<Chart | null>(null);
  const fitted = useRef(false); // the first data fits the view; a refresh never takes the viewer's zoom away

  const st = data?.stats;
  const perp = s.instrument === "perp";
  const has = !!st && perp; // only a perpetual has candles to draw

  // The chart itself, made once per appearance, when there is a track to draw (its box exists only then).
  useEffect(() => {
    if (!box.current) return;
    const api = createChart(box.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: theme.text, fontSize: 11, fontFamily: CHART_FONT, attributionLogo: false },
      grid: { vertLines: { color: theme.grid }, horzLines: { color: theme.grid } },
      rightPriceScale: { borderColor: theme.border },
      crosshair: { mode: CrosshairMode.Normal, vertLine: { color: theme.crosshair, style: LineStyle.Dotted }, horzLine: { color: theme.crosshair, style: LineStyle.Dotted } },
      timeScale: {
        borderColor: theme.border,
        timeVisible: true,
        secondsVisible: false,
        tickMarkFormatter: (t: Time, type: TickMarkType) =>
          typeof t !== "number" ? null : type >= TickMarkType.Time ? local(t, { hour: "2-digit", minute: "2-digit" }) : local(t, { day: "2-digit", month: "short" }),
      },
      localization: { timeFormatter: (t: Time) => (typeof t === "number" ? local(t, { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) : "") },
    });
    const candles = api.addSeries(CandlestickSeries, {
      upColor: theme.profit, downColor: theme.loss, wickUpColor: theme.profit, wickDownColor: theme.loss, borderVisible: false,
      priceFormat: { type: "price", precision: 2, minMove: 0.01 },
    });
    chart.current = { api, candles, marks: createSeriesMarkers(candles, []), lines: [] };
    fitted.current = false;
    return () => {
      api.remove();
      chart.current = null;
    };
  }, [theme, has]);

  // The data, set again on every refresh.
  useEffect(() => {
    const c = chart.current;
    if (!c || !data?.candles.length) return;
    const rows = data.candles;
    c.candles.setData(rows.map((r) => ({ time: r.t as UTCTimestamp, open: r.open, high: r.high, low: r.low, close: r.close })));

    for (const line of c.lines) c.candles.removePriceLine(line);
    // Entry, and a perpetual's stop and target, over the candles; the scale takes them in so none sits off screen.
    // A trailing stop adds, dotted, where it started (once trailed) or where trailing starts (until then).
    const trail = s.trail;
    const levels: [number | null, string, string, LineStyle][] = [
      [s.entry_spot, "entry", theme.entry, LineStyle.Dashed],
      [s.stop_price, trail?.active ? "trail stop" : "stop", theme.loss, LineStyle.Dashed],
      [s.target_price, "target", theme.profit, LineStyle.Dashed],
      trail?.active ? [trail.initial_stop, "initial stop", theme.crosshair, LineStyle.Dotted] : [trail?.start ?? null, "trail from", theme.crosshair, LineStyle.Dotted],
    ];
    c.lines = levels.flatMap(([price, title, color, lineStyle]) =>
      price == null ? [] : [c.candles.createPriceLine({ price, title, color, lineStyle, lineWidth: 1, axisLabelVisible: true })],
    );
    c.candles.applyOptions({ autoscaleInfoProvider: reach(levels.flatMap(([v]) => (v == null ? [] : [v]))) });

    const first = rows[0].t as UTCTimestamp, last = rows[rows.length - 1].t as UTCTimestamp;
    const short = s.kind === "short";
    const marks: SeriesMarker<Time>[] = [
      { time: first, position: short ? "aboveBar" : "belowBar", shape: short ? "arrowDown" : "arrowUp", color: theme.entry, text: short ? "sell" : "buy" },
    ];
    if (!open) marks.push({ time: last, position: short ? "belowBar" : "aboveBar", shape: "circle", color: theme.entry, text: "out" });
    c.marks.setMarkers(marks);

    if (!fitted.current) {
      c.api.timeScale().fitContent();
      fitted.current = true;
    }
  }, [data, s, open, theme]);

  return (
    <div className="space-y-3">
      <LoadError error={error} />
      {!data && !error && <Loading rows={3} />}
      {data && !st && (
        <p className="text-[12.5px] text-muted-foreground">No track was recorded for this trade: it closed before tracking began.</p>
      )}
      {st && (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          <Stat label="Highest P&L" value={signed(st.peak.pnl, 4)} valueClass={tone(st.peak.pnl)} hint={detail(st.peak)} />
          <Stat label="Lowest P&L" value={signed(st.low.pnl, 4)} valueClass={tone(st.low.pnl)} hint={detail(st.low)} />
          <Stat label={open ? "P&L now" : "Ended at"} value={signed(st.now.pnl, 4)} valueClass={tone(st.now.pnl)} hint={detail(st.now)} />
          <Stat label="Gave back from the top" value={st.gave_back > 0 ? signed(-st.gave_back, 4) : "nothing"} valueClass={cn(st.gave_back > 0 && "text-loss")} hint="highest P&L less where it is" />
        </div>
      )}
      {has && <div ref={box} className="h-[420px] w-full" />}
      {st && data && <PnlStrip track={data} maxProfit={s.max_profit} maxLoss={s.max_loss} tall={!perp} open={open} />}
      {st && (
        <p className="text-[11.5px] text-muted-foreground">
          {perp ? `5-minute candles of the perpetual's mark, entry to ${open ? "now (refreshed every 5 seconds)" : "exit"}. The strip is the` : `Entry to ${open ? "now (refreshed every 5 seconds)" : "exit"}: the`} P&amp;L closing would have booked, fees included
          {perp ? "." : ", all legs together."}
        </p>
      )}
    </div>
  );
}
