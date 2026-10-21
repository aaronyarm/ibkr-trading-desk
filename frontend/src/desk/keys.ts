// Every hotkey the desk knows, with its DAS-style default. The trader can remap any of them;
// the map is saved with the settings so it follows them to any browser.

export type Binding = { id: string; label: string; group: string; defaultKey: string };

export const BINDINGS: Binding[] = [
  { id: "buy_orh_1", label: "Buy over the 1 min opening range high", group: "Entry", defaultKey: "F8" },
  { id: "buy_orh_5", label: "Buy over the 5 min opening range high", group: "Entry", defaultKey: "F9" },
  { id: "buy_orh_1_50", label: "½R buy over the 1 min opening range high", group: "Entry", defaultKey: "" },
  { id: "buy_orh_5_50", label: "½R buy over the 5 min opening range high", group: "Entry", defaultKey: "" },
  { id: "buy_100_lod", label: "1R buy, stop under the low of day", group: "Entry", defaultKey: "Ctrl+2" },
  { id: "buy_50_lod", label: "½R buy, stop under the low of day", group: "Entry", defaultKey: "Ctrl+3" },
  { id: "buy_100_mid", label: "1R buy, stop at half the day's range", group: "Entry", defaultKey: "Ctrl+Y" },
  { id: "buy_50_mid", label: "½R buy, stop at half the day's range", group: "Entry", defaultKey: "F11" },
  { id: "buy_100_l3", label: "1R buy, stop under the 3-day low", group: "Entry", defaultKey: "Alt+4" },
  { id: "buy_50_l3", label: "½R buy, stop under the 3-day low", group: "Entry", defaultKey: "Alt+5" },
  { id: "buy_10", label: "Buy $10 risk, $1 stop", group: "Entry", defaultKey: "Ctrl+P" },
  { id: "freeroll", label: "Freeroll add", group: "Entry", defaultKey: "Ctrl+=" },
  { id: "test_open", label: "Test buy at the open", group: "Entry", defaultKey: "F10" },
  { id: "buy_100_pct", label: "1R buy, stop % of price under the entry", group: "Entry", defaultKey: "" },
  { id: "buy_50_pct", label: "½R buy, stop % of price under the entry", group: "Entry", defaultKey: "" },
  { id: "moo_100_pct", label: "1R buy at the open, stop % of price", group: "Entry", defaultKey: "" },
  { id: "moo_50_pct", label: "½R buy at the open, stop % of price", group: "Entry", defaultKey: "" },
  { id: "moo_100_l3", label: "1R buy at the open, stop under the 3-day low", group: "Entry", defaultKey: "" },
  { id: "moo_50_l3", label: "½R buy at the open, stop under the 3-day low", group: "Entry", defaultKey: "" },
  { id: "stop_lod", label: "Stop under the low of day", group: "Stop", defaultKey: "Ctrl+7" },
  { id: "stop_mid", label: "Stop at half the day's range", group: "Stop", defaultKey: "Ctrl+X" },
  { id: "stop_l3", label: "Stop under the 3-day low", group: "Stop", defaultKey: "Alt+3" },
  { id: "stop_be", label: "Stop to breakeven (your cost)", group: "Stop", defaultKey: "" },
  { id: "sell_33", label: "Sell 33%", group: "Exit", defaultKey: "Ctrl+5" },
  { id: "sell_50_last", label: "Sell 50% near the last", group: "Exit", defaultKey: "Ctrl+6" },
  { id: "sell_70", label: "Sell 70%, stop the rest at cost", group: "Exit", defaultKey: "Ctrl+4" },
  { id: "flatten", label: "Flatten the symbol", group: "Exit", defaultKey: "Ctrl+9" },
  { id: "panic", label: "Close every position", group: "Exit", defaultKey: "Ctrl+Q" },
  { id: "cancel_entries", label: "Cancel all orders except stops", group: "Exit", defaultKey: "" },
  { id: "cancel", label: "Cancel the symbol's orders", group: "Exit", defaultKey: "Ctrl+C" },
  { id: "chart:1", label: "Chart 3 min · today", group: "Chart", defaultKey: "F1" },
  { id: "chart:2", label: "Chart 15 min · today", group: "Chart", defaultKey: "F2" },
  { id: "chart:3", label: "Chart 1 hour · 15 days", group: "Chart", defaultKey: "F3" },
  { id: "chart:4", label: "Chart daily · 1 year", group: "Chart", defaultKey: "F4" },
  { id: "chart:5", label: "Chart weekly · 4 years", group: "Chart", defaultKey: "F5" },
  { id: "chart:6", label: "Chart monthly · 5 years", group: "Chart", defaultKey: "F6" },
  { id: "chart:7", label: "Chart 12 hour · 6 months", group: "Chart", defaultKey: "F7" },
  { id: "fit", label: "Reset the chart view", group: "Chart", defaultKey: "Insert" },
  { id: "zoom_in", label: "Zoom in", group: "Chart", defaultKey: "Num+" },
  { id: "zoom_out", label: "Zoom out", group: "Chart", defaultKey: "Num-" },
  { id: "hline", label: "Line at the crosshair", group: "Chart", defaultKey: "PageDown" },
  { id: "trend", label: "Draw a trendline", group: "Chart", defaultKey: "T" },
  { id: "news", label: "News markers on / off", group: "Chart", defaultKey: "N" },
  { id: "focus", label: "Jump to the order panel", group: "Desk", defaultKey: "End" },
  { id: "help", label: "Keyboard and hotkey editor", group: "Desk", defaultKey: "?" },
];

export const CHART_PRESETS: Record<string, [string, string]> = {
  "chart:1": ["3 min", "session"],
  "chart:2": ["15 min", "session"],
  "chart:3": ["1 hour", "15D"],
  "chart:4": ["1 day", "1Y"],
  "chart:5": ["1 week", "4Y"],
  "chart:6": ["1 month", "5Y"],
  "chart:7": ["12 hour", "6M"],
};

// Bindings that never place an order. Pop-out chart windows only answer these.
export const CHART_ONLY = new Set(BINDINGS.filter((item) => item.group === "Chart").map((item) => item.id));

// Actions that skip confirm mode. Getting out must never wait on a dialog.
export const IMMEDIATE = new Set(["panic", "flatten", "cancel", "cancel_entries"]);

// The desk keeps these for itself.
export const RESERVED = new Set(["Enter", "Escape", "/"]);

// Chrome handles these before a page sees them in a normal tab (an app window frees most).
export const BROWSER_KEYS = new Set([
  "Ctrl+T", "Ctrl+N", "Ctrl+W", "Ctrl+Tab", "Ctrl+Shift+Tab", "Ctrl+Shift+T", "Ctrl+Shift+N", "Ctrl+Shift+W",
  "Ctrl+1", "Ctrl+2", "Ctrl+3", "Ctrl+4", "Ctrl+5", "Ctrl+6", "Ctrl+7", "Ctrl+8", "Ctrl+9",
  "F11", "F12", "Alt+F4",
]);

const MODIFIER_KEYS = new Set(["Control", "Alt", "Shift", "Meta", "AltGraph", "CapsLock"]);

/** The key a keyboard event stands for, as "Ctrl+Alt+Shift+Key". Null for a bare modifier. */
export function comboOf(event: KeyboardEvent): string | null {
  if (MODIFIER_KEYS.has(event.key)) return null;
  let key: string;
  const code = event.code;
  let shiftCounts = true;
  if (code.startsWith("Key")) key = code.slice(3);
  else if (code.startsWith("Digit")) key = code.slice(5);
  else if (code === "NumpadAdd") key = "Num+";
  else if (code === "NumpadSubtract") key = "Num-";
  else if (code.startsWith("Numpad")) key = `Num${code.slice(6)}`;
  else if (code === "Equal") key = "=";
  else if (code === "Minus") key = "-";
  else if (/^F\d{1,2}$/.test(event.key)) key = event.key;
  else if (event.key.length === 1) {
    // Punctuation: the character itself already says whether Shift was down ("?" vs "/").
    key = event.key;
    shiftCounts = false;
  } else key = event.key;
  const parts = [];
  if (event.ctrlKey || event.metaKey) parts.push("Ctrl");
  if (event.altKey) parts.push("Alt");
  if (event.shiftKey && shiftCounts) parts.push("Shift");
  parts.push(key);
  return parts.join("+");
}

/** Binding id to combo, from the trader's saved map over the defaults. */
export function keymap(saved: Record<string, string> | undefined): Record<string, string> {
  const map: Record<string, string> = {};
  for (const binding of BINDINGS) map[binding.id] = saved && binding.id in saved ? saved[binding.id] : binding.defaultKey;
  return map;
}

/** Combo to binding id, for lookups on every key press. */
export function lookup(map: Record<string, string>): Map<string, string> {
  const out = new Map<string, string>();
  for (const [id, combo] of Object.entries(map)) if (combo) out.set(combo, id);
  return out;
}

export function typing(event: KeyboardEvent): boolean {
  const target = event.target as HTMLElement | null;
  if (!target || typeof target.closest !== "function") return false;
  return Boolean(target.closest("input, select, textarea, [contenteditable=true]"));
}

export function bindingFor(event: KeyboardEvent, table: Map<string, string>): string | null {
  if (event.repeat || typing(event)) return null;
  const combo = comboOf(event);
  return combo ? table.get(combo) ?? null : null;
}
