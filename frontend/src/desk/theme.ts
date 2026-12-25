import { useEffect, useState } from "react";

// Kept in this browser only. Dark stays the default until the trader picks light.
export type Theme = "dark" | "light";

const KEY = "desk.theme";

export type Palette = {
  bg: string;
  text: string;
  grid: string;
  border: string;
  up: string;
  down: string;
  stop: string;
  ext: string;
  accent: string;
  orh: string;
  avg: string;
  line: string;
  volMa: string;
  alert: string;
  avwap: string;
  channel: string;
  keltner: string;
  level: string;
  high52: string;
  cross: string;
  crossLabel: string;
  sessionUp: string;
  sessionDown: string;
  volUp: string;
  volDown: string;
};

const DARK: Palette = {
  bg: "#141c28",
  text: "#98a9bf",
  grid: "rgba(36,49,68,0.6)",
  border: "#243144",
  up: "#4fc49d",
  down: "#ef7f8c",
  stop: "#e7bb73",
  ext: "#f5a524",
  accent: "#8ab4ff",
  orh: "#b39dff",
  avg: "#98a9bf",
  line: "#b4c2d6",
  volMa: "#f2d24b",
  alert: "#c792ea",
  avwap: "#ff9f43",
  channel: "rgba(152, 169, 191, 0.55)",
  keltner: "rgba(90, 200, 190, 0.6)",
  level: "#7f91a8",
  high52: "#d7e0ec",
  cross: "#67788f",
  crossLabel: "#324257",
  sessionUp: "rgba(79,196,157,0.32)",
  sessionDown: "rgba(239,127,140,0.32)",
  volUp: "rgba(79,196,157,0.35)",
  volDown: "rgba(239,127,140,0.35)",
};

const LIGHT: Palette = {
  bg: "#ffffff",
  text: "#526070",
  grid: "rgba(196, 206, 218, 0.85)",
  border: "#d8dee7",
  up: "#0d8a62",
  down: "#c43b4b",
  stop: "#9a6b12",
  ext: "#c2410c",
  accent: "#2f6fed",
  orh: "#6b4ed4",
  avg: "#526070",
  line: "#3d4d63",
  volMa: "#9a6b12",
  alert: "#7c3aed",
  avwap: "#c2410c",
  channel: "rgba(82, 96, 112, 0.45)",
  keltner: "rgba(13, 122, 122, 0.55)",
  level: "#6b7c90",
  high52: "#1a2332",
  cross: "#7b8898",
  crossLabel: "#3d4d63",
  sessionUp: "rgba(13,138,98,0.28)",
  sessionDown: "rgba(196,59,75,0.28)",
  volUp: "rgba(13,138,98,0.4)",
  volDown: "rgba(196,59,75,0.4)",
};

let active: Palette = DARK;
let current: Theme = "dark";
const listeners = new Set<(theme: Theme) => void>();

// Chart code reads C.up at draw time. The proxy follows the theme that is on now.
export const C: Palette = new Proxy({} as Palette, {
  get(_target, prop: string) {
    return active[prop as keyof Palette];
  },
});

export function themeNow(): Theme {
  return current;
}

function paint(theme: Theme): void {
  current = theme;
  active = theme === "light" ? LIGHT : DARK;
  const root = document.documentElement;
  root.dataset.theme = theme;
  root.style.colorScheme = theme;
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", theme === "light" ? "#ffffff" : "#141c28");
  for (const listener of listeners) listener(theme);
}

export function bootTheme(): void {
  let saved: string | null = null;
  try {
    saved = window.localStorage.getItem(KEY);
  } catch {
    saved = null;
  }
  paint(saved === "light" ? "light" : "dark");
}

export function setTheme(theme: Theme): void {
  try {
    window.localStorage.setItem(KEY, theme);
  } catch {
    // Private windows can refuse storage. The theme still applies for this visit.
  }
  paint(theme);
}

export function useTheme(): Theme {
  const [theme, set] = useState(current);
  useEffect(() => {
    listeners.add(set);
    set(current);
    return () => {
      listeners.delete(set);
    };
  }, []);
  return theme;
}
