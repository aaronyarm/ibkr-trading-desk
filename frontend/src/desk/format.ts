// toLocaleString with options builds a formatter on every call; money is formatted dozens of times per update.
const MONEY = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

export function money(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return "—";
  const sign = value < 0 ? "-" : "";
  return `${sign}$${MONEY.format(Math.abs(value))}`;
}

const SYMBOLS: Record<string, string> = { USD: "$", GBP: "£", EUR: "€", CHF: "CHF ", CAD: "C$", JPY: "¥" };

/** Money in a holding's own currency: a London ETF's P&L is in pounds, not dollars. */
export function moneyIn(value: number | null | undefined, currency?: string): string {
  const text = money(value);
  if (!currency || currency === "USD" || text === "—") return text;
  return text.split("$").join(SYMBOLS[currency] ?? `${currency} `);
}

export function px(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return "—";
  return Math.abs(value) >= 1 ? value.toFixed(2) : value.toFixed(4);
}

export function signed(value: number | null | undefined, digits = 2): string {
  if (value == null || Number.isNaN(value)) return "—";
  const sign = value > 0 ? "+" : "";
  return `${sign}${value.toFixed(digits)}`;
}

export function pct(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return "—";
  const sign = value > 0 ? "+" : "";
  return `${sign}${value.toFixed(2)}%`;
}

export function tone(value: number | null | undefined): "up" | "down" | "flat" {
  if (value == null || value === 0) return "flat";
  return value > 0 ? "up" : "down";
}

export function roundPx(price: number): number {
  return Math.abs(price) >= 1 ? Math.round(price * 100) / 100 : Math.round(price * 10000) / 10000;
}

export function orderPrice(order: { type: string; stopPrice: number | null; limitPrice: number | null }): number | null {
  return order.type === "STP" || order.type === "STP LMT" ? order.stopPrice : order.limitPrice;
}

export function compact(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return "—";
  const abs = Math.abs(value);
  if (abs >= 1e9) return `${(value / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `${(value / 1e6).toFixed(2)}M`;
  if (abs >= 1e3) return `${(value / 1e3).toFixed(1)}K`;
  return String(Math.round(value));
}

export function num(value: number | null | undefined, digits = 2, suffix = ""): string {
  if (value == null || Number.isNaN(value)) return "—";
  return `${value.toFixed(digits)}${suffix}`;
}
