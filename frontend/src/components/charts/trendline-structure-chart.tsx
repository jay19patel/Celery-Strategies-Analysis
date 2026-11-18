"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  CandlestickSeries,
  ColorType,
  createChart,
  LineSeries,
  LineStyle,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";

import { CHART_FONT, chartTheme, chartThemeOptions, useChartTheme } from "@/lib/theme";
import { Maximize2, TrendingUp } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { signed, usd } from "@/lib/format";
import type { Bar, HorizontalClusterItem, TrendlineItem } from "@/lib/types";
import { cn } from "@/lib/utils";

interface TrendlineStructureChartProps {
  bars: Bar[];
  trendlines: TrendlineItem[];
  clusters: HorizontalClusterItem[];
  symbol?: string;
  interval?: string;
  currentPrice?: number;
  timezone?: "Local" | "UTC" | "IST";
  height?: number;
  onIntervalChange?: (interval: "15m" | "1h" | "1d") => void;
  className?: string;
}

/** One rung of the ladder: a trendline at where it is now, or a flat level. */
interface Rung {
  price: number;
  pct: number;
  what: string;
  touches: number;
  line?: TrendlineItem;
}

const PER_SIDE = 3;

function describe(c: HorizontalClusterItem): string {
  if (c.kind === "support") return "Old lows";
  if (c.kind === "resistance") return "Old highs";
  return "Level hit from both sides";
}

/**
 * The trendlines and flat levels as a ladder: the nearest three above and below price in plain words,
 * then a candle chart with only the nearest of each side drawn. Every line at once read as noise.
 */
export function TrendlineStructureChart({
  bars,
  trendlines,
  clusters,
  symbol = "BTC",
  interval = "15m",
  currentPrice = 0,
  timezone = "IST",
  height = 360,
  onIntervalChange,
  className,
}: TrendlineStructureChartProps) {
  const chartContainerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const trendlineSeriesRefs = useRef<ISeriesApi<"Line">[]>([]);
  const priceLineRefs = useRef<IPriceLine[]>([]);

  // Bumped every time the chart is rebuilt (a height or timezone change). Everything that fills
  // the chart depends on it, so a rebuild is always followed by a refill — without it the new
  // chart stays empty of its candles and lines until their own data happens to change.
  const [built, setBuilt] = useState(0);

  // Clean data sorted by time
  const sortedBars = useMemo(() => {
    const list = [...bars].sort((a, b) => a.time - b.time);
    const seen = new Set<number>();
    const out: Bar[] = [];
    for (const b of list) {
      if (!seen.has(b.time)) {
        seen.add(b.time);
        out.push(b);
      }
    }
    return out;
  }, [bars]);

  const price = sortedBars.length ? sortedBars[sortedBars.length - 1].close : currentPrice;

  // A broken trendline is no longer a level; a flat level price crossed still is (it changes side).
  const { above, below } = useMemo(() => {
    if (!price) return { above: [] as Rung[], below: [] as Rung[] };
    const rungs: Rung[] = [
      ...trendlines
        .filter((t) => t.status !== "broken")
        .map((t) => ({
          price: t.current_price,
          pct: 100 * (t.current_price / price - 1),
          what: `${t.slope >= 0 ? "Rising" : "Falling"} ${t.kind} trendline`,
          touches: t.touches,
          line: t,
        })),
      ...clusters.map((c) => ({ price: c.price, pct: 100 * (c.price / price - 1), what: describe(c), touches: c.touches })),
    ];
    return {
      above: rungs.filter((r) => r.pct >= 0).sort((a, b) => a.pct - b.pct).slice(0, PER_SIDE),
      below: rungs.filter((r) => r.pct < 0).sort((a, b) => b.pct - a.pct).slice(0, PER_SIDE),
    };
  }, [clusters, price, trendlines]);

  const resistance = above[0];
  const support = below[0];

  // The appearance follows the system; a switch restyles the chart without rebuilding it.
  const theme = useChartTheme();
  useEffect(() => {
    chartRef.current?.applyOptions(chartThemeOptions(theme));
  }, [theme, built]);

  // Initialize chart
  useEffect(() => {
    if (!chartContainerRef.current) return;

    const t0 = chartTheme();
    const chart = createChart(chartContainerRef.current, {
      height,
      layout: {
        background: { type: ColorType.Solid, color: "transparent" },
        textColor: t0.text,
        fontSize: 11,
        fontFamily: CHART_FONT,
        attributionLogo: false,
      },
      grid: {
        vertLines: { color: t0.grid },
        horzLines: { color: t0.grid },
      },
      rightPriceScale: {
        borderColor: t0.border,
        scaleMargins: { top: 0.1, bottom: 0.1 },
      },
      timeScale: {
        borderColor: t0.border,
        timeVisible: true,
        secondsVisible: false,
        tickMarkFormatter: (t: Time) => {
          const d = new Date((t as number) * 1000);
          if (timezone === "IST") {
            const ist = new Date(d.getTime() + 5.5 * 3600 * 1000);
            return `${String(ist.getUTCHours()).padStart(2, "0")}:${String(ist.getUTCMinutes()).padStart(2, "0")}`;
          }
          if (timezone === "UTC") {
            return `${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")}`;
          }
          return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
        },
      },
      crosshair: {
        vertLine: { color: t0.crosshair, width: 1, style: LineStyle.Dashed },
        horzLine: { color: t0.crosshair, width: 1, style: LineStyle.Dashed },
      },
      handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: true },
      handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true },
    });
    chartRef.current = chart;
    setBuilt((n) => n + 1);  // the chart is empty: every effect that fills it now runs again

    candleSeriesRef.current = chart.addSeries(CandlestickSeries, {
      upColor: "#00b852",
      downColor: "#eb5757",
      borderVisible: false,
      wickUpColor: "#00b852",
      wickDownColor: "#eb5757",
      priceFormat: { type: "price", precision: 1, minMove: 0.1 },
    });

    const handleResize = () => {
      if (chartContainerRef.current) {
        chart.applyOptions({ width: chartContainerRef.current.clientWidth });
      }
    };
    window.addEventListener("resize", handleResize);

    return () => {
      window.removeEventListener("resize", handleResize);
      chart.remove();
      chartRef.current = null;
      // Every series and price line belonged to the chart just removed. Held on to, the next mount
      // would hand the new chart handles into the old one and lightweight-charts would throw.
      candleSeriesRef.current = null;
      trendlineSeriesRefs.current = [];
      priceLineRefs.current = [];
    };
  }, [height, timezone]);

  useEffect(() => {
    if (!candleSeriesRef.current || !sortedBars.length) return;
    candleSeriesRef.current.setData(
      sortedBars.map((b) => ({ time: b.time as UTCTimestamp, open: b.open, high: b.high, low: b.low, close: b.close })),
    );
  }, [built, sortedBars]);

  // Only the nearest support and resistance: a trendline as its line and ray, a flat level as a price line.
  useEffect(() => {
    const chart = chartRef.current;
    const candles = candleSeriesRef.current;
    if (!chart || !candles || !sortedBars.length) return;
    for (const s of trendlineSeriesRefs.current) chart.removeSeries(s);
    for (const pl of priceLineRefs.current) candles.removePriceLine(pl);
    trendlineSeriesRefs.current = [];
    priceLineRefs.current = [];

    const latestTime = sortedBars[sortedBars.length - 1].time;
    for (const [rung, color, title] of [[support, "#10b981", "Support"], [resistance, "#ef4444", "Resistance"]] as const) {
      if (!rung) continue;
      const tl = rung.line;
      if (!tl) {
        priceLineRefs.current.push(
          candles.createPriceLine({ price: rung.price, color, lineWidth: 2, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title }),
        );
        continue;
      }
      const series = chart.addSeries(LineSeries, {
        color,
        lineWidth: 2,
        priceLineVisible: false,
        lastValueVisible: false,
        crosshairMarkerVisible: false,
      });
      const points = [
        { time: tl.start_time as UTCTimestamp, value: tl.start_price },
        { time: tl.end_time as UTCTimestamp, value: tl.end_price },
      ];
      if (latestTime > tl.end_time) points.push({ time: latestTime as UTCTimestamp, value: tl.current_price });
      series.setData(points.sort((a, b) => (a.time as number) - (b.time as number)));
      trendlineSeriesRefs.current.push(series);
    }
  }, [built, resistance, sortedBars, support]);

  const summary =
    support && resistance
      ? `Price is between support ${usd(support.price, 1)} (${signed(support.pct, 2)}%) and resistance ${usd(resistance.price, 1)} (${signed(resistance.pct, 2)}%). Closer to ${Math.abs(support.pct) <= Math.abs(resistance.pct) ? "support" : "resistance"}.`
      : support
        ? `No level above in view. Nearest support ${usd(support.price, 1)} (${signed(support.pct, 2)}%).`
        : resistance
          ? `No level below in view. Nearest resistance ${usd(resistance.price, 1)} (${signed(resistance.pct, 2)}%).`
          : "No trendline or level found on this timeframe yet.";

  const row = (r: Rung, nearest: boolean, tone: string) => (
    <li key={`${r.what}${r.price}`} className={cn("flex items-center gap-3 px-3 py-1.5", nearest && "bg-secondary/60")}>
      <span className="num w-24 font-semibold">{usd(r.price, 1)}</span>
      <span className={cn("num w-16 text-right", tone)}>{signed(r.pct, 2)}%</span>
      <span className="flex-1 text-muted-foreground">
        {r.what}, {r.touches} touches
      </span>
      {nearest && <span className="text-[11px] font-medium text-foreground">nearest</span>}
    </li>
  );

  return (
    <Card className={`border-border/80  ${className ?? ""}`}>
      <CardHeader className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between pb-2">
        <div className="space-y-0.5">
          <CardTitle className="text-sm font-semibold flex items-center gap-2">
            <TrendingUp className="size-4 text-blue-600" />
            {symbol} support and resistance ({interval})
          </CardTitle>
          <p className="text-xs text-muted-foreground">Trendlines and flat levels from swing highs and lows, nearest first.</p>
        </div>

        <div className="flex items-center gap-1.5">
          {onIntervalChange && (
            <div className="flex items-center rounded-lg bg-secondary/60 p-1">
              {(["15m", "1h", "1d"] as const).map((tf) => (
                <button
                  key={tf}
                  type="button"
                  onClick={() => onIntervalChange(tf)}
                  className={`rounded-md px-2.5 py-0.5 font-mono text-xs font-semibold transition-colors ${
                    interval === tf
                      ? "bg-background text-foreground ring-1 ring-border"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  {tf}
                </button>
              ))}
            </div>
          )}
          <Button
            variant="outline"
            size="sm"
            onClick={() => chartRef.current?.timeScale().fitContent()}
            className="h-7 px-2 text-xs text-muted-foreground hover:text-foreground"
            title="Reset zoom"
            aria-label="Reset zoom"
          >
            <Maximize2 className="size-3" />
          </Button>
        </div>
      </CardHeader>

      <CardContent className="space-y-3 pt-0">
        <p className="text-[13px]">{summary}</p>

        <div className="overflow-hidden rounded-lg border text-[12.5px]">
          <div className="bg-loss-soft px-3 py-1 text-[10.5px] font-semibold uppercase tracking-wide text-loss">Above: resistance</div>
          <ul>{above.slice().reverse().map((r) => row(r, r === resistance, "text-loss"))}</ul>
          <div className="num flex items-center gap-2 border-y bg-muted px-3 py-1.5 font-semibold">
            Price {price ? usd(price, 1) : "—"}
          </div>
          <ul>{below.map((r) => row(r, r === support, "text-profit"))}</ul>
          <div className="bg-profit-soft px-3 py-1 text-[10.5px] font-semibold uppercase tracking-wide text-profit">Below: support</div>
        </div>

        <div ref={chartContainerRef} className="relative w-full rounded-lg border bg-background" style={{ height }} />
      </CardContent>
    </Card>
  );
}
