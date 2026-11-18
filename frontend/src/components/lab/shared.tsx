import type { EdgeVerdict } from "@/lib/types";
import { num, pnlClass } from "@/lib/format";
import { cn } from "@/lib/utils";

export const VERDICT: Record<EdgeVerdict, { tone: "default" | "profit" | "loss" | "warn"; text: string }> = {
  unproven: { tone: "default", text: "unproven" },
  positive: { tone: "profit", text: "keep · proven edge" },
  negative: { tone: "loss", text: "drop · proven losing" },
  unclear: { tone: "warn", text: "not proven either way" },
};

export const DIRECTION: Record<number, { text: string; tone: "profit" | "loss" | "outline" }> = {
  1: { text: "long", tone: "profit" },
  [-1]: { text: "short", tone: "loss" },
  0: { text: "neutral", tone: "outline" },
};

export const rText = (v: number | null | undefined, digits = 2) =>
  v === null || v === undefined ? "—" : `${v > 0 ? "+" : ""}${num(v, digits)}R`;

/** A result in R, coloured by its sign. */
export function R({ v, digits = 2, className }: { v: number | null | undefined; digits?: number; className?: string }) {
  return <span className={cn("num", pnlClass(v), className)}>{rText(v, digits)}</span>;
}

export const TOOLTIP_STYLE = {
  backgroundColor: "var(--popover)", color: "var(--popover-foreground)", borderRadius: 12, border: "none",
  boxShadow: "0 8px 30px rgb(0 0 0 / 0.16)", fontSize: 12,
};
