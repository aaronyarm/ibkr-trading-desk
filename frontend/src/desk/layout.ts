import { useEffect, useState } from "react";
import { DEFAULT_OVERLAYS, type OverlayKey, type Studies } from "./chartExtras";

// How the trader arranged the screen. Kept in this browser only.
export type NewsMode = "all" | "positive" | "negative" | "off";

export type Layout = {
  charts: 1 | 2 | 4;
  // What a maximized chart returns to.
  lastCharts?: 2 | 4;
  dir: "row" | "col";
  split: number;
  single: string;
  rail: number;
  dock: number;
  watch: number;
  railOpen: boolean;
  dockOpen: boolean;
  watchOpen: boolean;
  // News markers per chart pane id. A pane missing here shows all.
  newsMode: Record<string, NewsMode>;
  // Levels and studies shown on every chart.
  overlays: OverlayKey[];
  // Moving-average and volume-average labels and lines, for every chart.
  studies: Studies;
};

export const DEFAULT_LAYOUT: Layout = {
  charts: 2,
  dir: "row",
  split: 0.44,
  single: "m",
  rail: 320,
  dock: 232,
  watch: 228,
  railOpen: true,
  dockOpen: true,
  watchOpen: true,
  newsMode: {},
  overlays: DEFAULT_OVERLAYS,
  studies: {},
};

export const LIMITS = {
  split: [0.15, 0.85],
  rail: [288, 560],
  dock: [120, 560],
  watch: [180, 420],
} as const;

// v2: the workspace layout (watchlist column, trade panel, book under the charts).
const KEY = "desk.layout.v2";

export function clamp(value: number, [low, high]: readonly [number, number]): number {
  return Math.min(high, Math.max(low, value));
}

export function loadLayout(): Layout {
  try {
    const raw = window.localStorage.getItem(KEY);
    if (!raw) return DEFAULT_LAYOUT;
    return { ...DEFAULT_LAYOUT, ...JSON.parse(raw) };
  } catch {
    return DEFAULT_LAYOUT;
  }
}

export function saveLayout(layout: Layout): void {
  try {
    window.localStorage.setItem(KEY, JSON.stringify(layout));
  } catch {
    // Private windows can refuse storage. The layout still works for this visit.
  }
}

// A phone held either way: narrow portrait, or short landscape.
export const PHONE_QUERY = "(max-width: 800px), (max-height: 500px) and (max-width: 1000px)";

export function usePhone(): boolean {
  const [phone, setPhone] = useState(() => window.matchMedia(PHONE_QUERY).matches);
  useEffect(() => {
    const media = window.matchMedia(PHONE_QUERY);
    const onChange = () => setPhone(media.matches);
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, []);
  return phone;
}

export function useNarrow(width = 1000): boolean {
  const query = `(max-width: ${width}px)`;
  const [narrow, setNarrow] = useState(() => window.matchMedia(query).matches);
  useEffect(() => {
    const media = window.matchMedia(query);
    const onChange = () => setNarrow(media.matches);
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, [query]);
  return narrow;
}
