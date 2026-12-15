// Canvas charts cannot read CSS variables, so their colours live here, matching globals.css (dark only).
const THEME = {
  text: "#8a96a8",
  grid: "rgba(143, 166, 179, 0.08)",
  border: "#2a3142",
  crosshair: "#5c6678",
  profit: "#3cc48f",
  loss: "#f2666b",
  entry: "#8b90f0",
};

export const CHART_FONT = '-apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", Roboto, sans-serif';

/** The chart colours. */
export function useChartTheme() {
  return THEME;
}
