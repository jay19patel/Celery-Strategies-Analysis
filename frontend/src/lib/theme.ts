"use client";

import { useSyncExternalStore } from "react";

// Canvas charts cannot read CSS variables, so their colours live here, one set per appearance.
const QUERY = "(prefers-color-scheme: dark)";

const LIGHT = {
  text: "#6e6e73",
  grid: "rgba(60, 60, 67, 0.08)",
  border: "#e3e3e8",
  crosshair: "#aeaeb2",
  profit: "#18794e",
  loss: "#c62a2f",
  entry: "#007aff",
};

const DARK: ChartTheme = {
  text: "#98989f",
  grid: "rgba(235, 235, 245, 0.07)",
  border: "#38383a",
  crosshair: "#636366",
  profit: "#2fbf71",
  loss: "#f0565b",
  entry: "#4da3ff",
};

type ChartTheme = typeof LIGHT;

export const CHART_FONT = '-apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", Roboto, sans-serif';

function subscribe(onChange: () => void) {
  const m = window.matchMedia(QUERY);
  m.addEventListener("change", onChange);
  return () => m.removeEventListener("change", onChange);
}

/** The colours for the appearance, re-rendering when the system switches between light and dark. */
export function useChartTheme(): ChartTheme {
  const dark = useSyncExternalStore(subscribe, () => window.matchMedia(QUERY).matches, () => false);
  return dark ? DARK : LIGHT;
}
