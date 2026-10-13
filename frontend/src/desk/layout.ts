import { useEffect, useState } from "react";

// How the trader arranged the screen. Kept in this browser only.
export type NewsMode = "all" | "positive" | "negative" | "off";

export type Layout = {
  charts: 1 | 2;
  dir: "row" | "col";
  split: number;
  single: string;
  rail: number;
  dock: number;
  lists: number;
  account: number;
  railOpen: boolean;
  dockOpen: boolean;
  // News markers per chart pane id. A pane missing here shows all.
  newsMode: Record<string, NewsMode>;
};

export const DEFAULT_LAYOUT: Layout = {
  charts: 2,
  dir: "row",
  split: 0.44,
  single: "m",
  rail: 356,
  dock: 236,
  lists: 470,
  account: 270,
  railOpen: true,
  dockOpen: true,
  newsMode: {},
};

export const LIMITS = {
  split: [0.15, 0.85],
  rail: [280, 620],
  dock: [120, 560],
  lists: [280, 700],
  account: [200, 560],
} as const;

const KEY = "desk.layout.v1";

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
