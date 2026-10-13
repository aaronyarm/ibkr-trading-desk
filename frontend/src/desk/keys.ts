const CHARTS: Record<string, [string, string]> = {
  F1: ["3 min", "session"],
  F2: ["15 min", "session"],
  F3: ["1 hour", "15D"],
  F4: ["1 day", "1Y"],
  F5: ["1 week", "4Y"],
  F6: ["1 month", "5Y"],
  F7: ["12 hour", "6M"],
};

function typing(event: KeyboardEvent): boolean {
  const tag = (event.target as HTMLElement | null)?.tagName;
  return tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA";
}

export function actionFor(event: KeyboardEvent): string | null {
  if (event.repeat || typing(event)) return null;
  const key = event.key.toLowerCase();
  if (event.ctrlKey && key === "q") return "panic";
  if (event.ctrlKey && key === "c") return "cancel";
  if (event.ctrlKey && key === "2") return "buy_100_lod";
  if (event.ctrlKey && key === "3") return "buy_50_lod";
  if (event.ctrlKey && key === "4") return "sell_70";
  if (event.ctrlKey && key === "5") return "sell_33";
  if (event.ctrlKey && key === "6") return "sell_50_last";
  if (event.ctrlKey && key === "7") return "stop_lod";
  if (event.ctrlKey && key === "9") return "flatten";
  if (event.ctrlKey && key === "p") return "buy_10";
  if (event.ctrlKey && key === "x") return "stop_mid";
  if (event.ctrlKey && key === "y") return "buy_100_mid";
  if (event.ctrlKey && key === "z") return "stop_be";
  if (event.ctrlKey && event.code === "Equal") return "freeroll";
  if (event.altKey && event.code === "Digit1") return "stop_ema10";
  if (event.altKey && event.code === "Digit2") return "stop_ema20";
  if (event.key === "F8") return "buy_orh_1";
  if (event.key === "F9") return "buy_orh_5";
  if (event.key === "F10") return "test_open";
  if (event.key === "F11") return "buy_50_mid";
  return null;
}

export function chartFor(
  event: KeyboardEvent,
): { barSize: string; range: string } | "fit" | "in" | "out" | "hline" | "focus" | null {
  if (event.repeat || typing(event) || event.ctrlKey || event.metaKey || event.altKey) return null;
  if (CHARTS[event.key]) {
    const [barSize, range] = CHARTS[event.key];
    return { barSize, range };
  }
  if (event.key === "Insert") return "fit";
  if (event.code === "NumpadAdd") return "in";
  if (event.code === "NumpadSubtract") return "out";
  if (event.key === "PageDown") return "hline";
  if (event.key === "End") return "focus";
  return null;
}

// Actions that skip confirm mode. Getting out must never wait on a dialog.
export const IMMEDIATE = new Set(["panic", "flatten", "cancel"]);
