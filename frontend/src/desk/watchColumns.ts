import type { Quote } from "./types";
import { compact, num } from "./format";

// Watchlist metrics the trader can show, sort by and colour by. Kept in this browser.
export type ColumnKey = "changePct" | "gap" | "rvol" | "adr" | "float" | "short" | "sector" | "e10" | "e20" | "bo" | "high";
export type HeatKey = "change" | "rvol" | "off";

export type Column = {
  key: ColumnKey;
  label: string;
  title: string;
  value: (quote: Quote | undefined) => number | string | null | undefined;
  show: (quote: Quote | undefined) => string;
};

const signedPct = (value: number | null | undefined) => (value == null ? "—" : `${value > 0 ? "+" : ""}${value.toFixed(1)}%`);

export const COLUMNS: Column[] = [
  { key: "changePct", label: "Chg", title: "Change today", value: (q) => q?.changePct, show: (q) => signedPct(q?.changePct) },
  { key: "gap", label: "Gap", title: "Today's open vs yesterday's close", value: (q) => q?.gapPct, show: (q) => signedPct(q?.gapPct) },
  { key: "rvol", label: "RVOL", title: "Volume today vs the 20-day average", value: (q) => q?.rvol, show: (q) => num(q?.rvol, 1, "×") },
  { key: "adr", label: "ADR", title: "Average daily range, 20 days", value: (q) => q?.adr, show: (q) => num(q?.adr, 1, "%") },
  { key: "float", label: "Float", title: "Float shares (EP Desk)", value: (q) => q?.floatShares, show: (q) => (q?.floatShares ? compact(q.floatShares) : "—") },
  { key: "short", label: "Short", title: "Short interest, % of float (EP Desk)", value: (q) => q?.shortPct, show: (q) => num(q?.shortPct, 1, "%") },
  { key: "sector", label: "Sector", title: "Sector (EP Desk)", value: (q) => q?.sector, show: (q) => q?.sector ?? "—" },
  { key: "e10", label: "10E", title: "Distance from the 10-day EMA", value: (q) => q?.fromEma10, show: (q) => signedPct(q?.fromEma10) },
  { key: "e20", label: "20E", title: "Distance from the 20-day EMA", value: (q) => q?.fromEma20, show: (q) => signedPct(q?.fromEma20) },
  { key: "bo", label: "BO", title: "Sessions since the last close at a new 20-day high (0 = today)", value: (q) => q?.breakoutDays, show: (q) => (q?.breakoutDays == null ? "—" : `${q.breakoutDays}d`) },
  { key: "high", label: "52wH", title: "Distance from the 52-week high", value: (q) => q?.fromHigh, show: (q) => signedPct(q?.fromHigh) },
];

export type WatchPrefs = { cols: ColumnKey[]; heat: HeatKey };
export const DEFAULT_PREFS: WatchPrefs = { cols: ["rvol", "adr", "gap"], heat: "change" };
const KEY = "desk.watch.v1";

export function loadPrefs(): WatchPrefs {
  try {
    const raw = window.localStorage.getItem(KEY);
    if (!raw) return DEFAULT_PREFS;
    const saved = JSON.parse(raw) as Partial<WatchPrefs>;
    const known = new Set(COLUMNS.map((column) => column.key));
    return {
      cols: (saved.cols ?? DEFAULT_PREFS.cols).filter((key) => known.has(key)),
      heat: saved.heat === "rvol" || saved.heat === "off" ? saved.heat : "change",
    };
  } catch {
    return DEFAULT_PREFS;
  }
}

export function savePrefs(prefs: WatchPrefs): void {
  try {
    window.localStorage.setItem(KEY, JSON.stringify(prefs));
  } catch {
    // Storage can be refused; the choice still holds for this visit.
  }
}

/** Left-edge colour for a row: green or red by today's move, or amber by relative volume. Transparent when flat. */
export function heatColor(quote: Quote | undefined, heat: HeatKey): string {
  if (!quote || heat === "off") return "transparent";
  if (heat === "rvol") {
    const strength = Math.min(1, Math.max(0, ((quote.rvol ?? 0) - 1) / 3));
    return strength > 0 ? `rgba(242, 210, 75, ${0.15 + strength * 0.85})` : "transparent";
  }
  if (!quote.last) return "transparent";
  const strength = Math.min(1, Math.abs(quote.changePct) / 6);
  if (strength < 0.04) return "transparent";
  return quote.changePct >= 0 ? `rgba(79, 196, 157, ${0.2 + strength * 0.8})` : `rgba(239, 127, 140, ${0.2 + strength * 0.8})`;
}
