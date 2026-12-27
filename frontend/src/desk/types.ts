export type Bar = {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
};

export type Quote = {
  symbol: string;
  bid: number;
  ask: number;
  last: number;
  change: number;
  changePct: number;
  high: number;
  low: number;
  volume: number;
  // Today's VWAP from IB (RT Volume). Null until IB sends one.
  vwap?: number | null;
  adr: number | null;
  rvol: number | null;
  fromHigh: number | null;
  gapPct?: number | null;
  fromEma10?: number | null;
  fromEma20?: number | null;
  breakoutDays?: number | null;
  halted?: boolean;
  floatShares?: number | null;
  shortPct?: number | null;
  sector?: string | null;
};

export type Levels = {
  symbol: string;
  prevHigh: number | null;
  prevLow: number | null;
  prevClose: number | null;
  open: number | null;
  pmHigh: number | null;
  pmLow: number | null;
  pmClose?: number | null;
  high52w: number | null;
  dayHigh?: number | null;
  dayLow?: number | null;
};

export type ChartMark = { t: number; kind: "fill" | "stop"; side?: string; qty?: number; price: number; label: string };

export type Position = {
  symbol: string;
  // Trading currency. Prices and P&L for a non-USD holding are in this currency.
  currency?: string;
  qty: number;
  avgCost: number;
  last: number;
  openPnl: number;
  openPnlPct: number;
  pctAccount: number;
  // Today's realized P&L on the symbol (partial sells) and the unrealized P&L on the shares held.
  realizedPnl?: number;
  unrealizedPnl?: number;
  stop: number | null;
  stopOrderId: string | null;
  // Shares no working stop covers. The risk figures leave them out.
  uncovered?: number;
  // Stop distance from the average cost, in %. Negative = stop over cost.
  stopPct?: number | null;
  // Loss against the average cost if the stop fills, in the holding's currency. Negative = profit locked in.
  openRisk?: number | null;
  riskDollars: number | null;
  riskPct: number | null;
  openR: number;
  // Today's P&L on the holding: IB's own figure in live. null until there is a price.
  dayPnl?: number | null;
  dayR?: number | null;
  // A long-term holding the trader marked core: no stop warnings, outside trade risk.
  core?: boolean;
  riskR: number | null;
  belowEma10: boolean | null;
  belowEma20: boolean | null;
  breakeven: boolean | null;
  lockedR: number | null;
  openedDay?: string;
  daysHeld?: number;
};

export type WorkingOrder = {
  id: string;
  symbol: string;
  side: string;
  qty: number;
  type: string;
  limitPrice: number | null;
  stopPrice: number | null;
  status: string;
  tif: string;
  label: string;
  active: boolean;
};

export type Fill = {
  time: string;
  symbol: string;
  side: string;
  qty: number;
  price: number;
  // Realized P&L of a closing fill (IB's figure, net of commission). Null on an opening fill.
  pnl?: number | null;
};

export type Pane = {
  id: string;
  barSize: string;
  range: string;
  symbol: string;
  bars: Bar[];
  error: string;
  ext: boolean;
  // Pinned symbol; empty follows the desk's symbol.
  link: string;
};

export type Account = {
  netLiq: number;
  cash: number;
  buyingPower: number;
  excessLiquidity: number;
  dayPnl: number;
  unrealized: number;
  realized: number;
  rDollars: number;
  dayR: number;
};

export type DepthLevel = { price: number; size: number };
export type Print = { time: string; price: number; size: number; side: "buy" | "sell" | "mid" };
export type LastBar = { paneId: string; symbol: string; bar: Bar };

export type GatewayMode = { enabled: boolean; managed: boolean; reason: string; account?: string };
// approvalSince: epoch seconds the live login started waiting on the IBKR Mobile approval, or null.
// Combined risk across the trades; core holdings are counted apart. Risk is to the working stops (an estimate: gaps lose more).
export type Portfolio = {
  trades: number;
  core: number;
  riskDollars: number;
  riskR: number | null;
  riskPct: number | null;
  exposurePct: number;
  coreExposurePct: number;
  unprotected: string[];
  sectors: { name: string; pct: number }[];
};

export type GatewayInfo = { modes: { paper: GatewayMode; live: GatewayMode }; connecting: boolean; approvalSince?: number | null };

export type EpFeed = { enabled: boolean; list: string; refreshing: boolean };

export type PriceAlert = {
  id: number;
  symbol: string;
  kind: "above" | "below" | "orh1" | "orh5" | "chg_up" | "chg_down" | "rvol" | "time";
  value: number | null;
  note: string;
  text: string;
  created: number;
  fired: number | null;
  firedPrice: number | null;
  repeat: boolean;
  action: string;
  actionText: string;
  confirm: boolean;
};

export type PendingAction = { alertId: number; symbol: string; action: string; text: string; expires: number };

export type TelegramPrefs = { enabled: boolean; categories: Record<string, string>; off: string[] };

export type MacroStep =
  | { do: "sell"; pct: number }
  | { do: "stop"; at: "be" | "lod" | "mid" | "l3" | "ema10" | "ema20" }
  | { do: "trail"; mode: "ema10" | "ema20" | "off" }
  | { do: "cancel_entries" }
  | { do: "flatten" };
export type Macro = { id: string; name: string; key: string; steps: MacroStep[]; lines: string[] };

export type CalendarDay = { date: string; name: string; close: string | null };

/** An opening-range entry asked for before the range exists. The desk sends it when the range is set. */
export type ArmedEntry = {
  id: number;
  symbol: string;
  minutes: 1 | 5;
  size: "100" | "50";
  day: string;
  status: "armed" | "sending" | "working" | "filled" | "cancelled" | "skipped" | "refused" | "missed" | "failed" | "ended" | "check";
  text: string;
  what: string;
  // Still waiting for its range, or working at IB.
  live: boolean;
  trigger: number | null;
  stop: number | null;
  rangeHigh: number | null;
  rangeLow: number | null;
};

export type DeskState = {
  armed?: ArmedEntry[];
  calendar?: CalendarDay[];
  pendingActions?: PendingAction[];
  macros?: Macro[];
  telegram?: TelegramPrefs;
  alerts?: PriceAlert[];
  epOrhAlerts?: boolean;
  levels?: Levels;
  marks?: ChartMark[];
  // Marks for charts pinned to a symbol other than the desk's, by symbol.
  paneMarks?: Record<string, ChartMark[]>;
  benchmark?: [number, number][];
  gateway?: GatewayInfo;
  portfolio?: Portfolio;
  epFeed?: EpFeed;
  mode: "demo" | "paper" | "live" | "down";
  ready: boolean;
  accountId: string;
  symbol: string;
  delayed: boolean;
  note: string;
  message: string;
  quotes: Quote[];
  positions: Position[];
  orders: WorkingOrder[];
  fills: Fill[];
  panes: Pane[];
  lists: Record<string, string[]>;
  account: Account;
  tape: Print[];
  depth: { bids: DepthLevel[]; asks: DepthLevel[] };
  depthError: string;
  tapeError: string;
  settings: Settings;
  openingRange: { m1: number | null; m5: number | null };
  daily: Daily;
  trails: Record<string, TrailState>;
  sparks: Record<string, number[]>;
  guard: Guard;
  history: PastOrder[];
  health: Health;
  reconcile: Reconcile | null;
  // Synced with IBKR since the trader last confirmed the holdings: buys are off until then.
  holdingsCheck?: boolean;
  // Positions with no stop, or stops that do not match the shares, past the grace.
  stopAlerts?: string[];
  // Held symbols whose next exit asks first, and why.
  exitChecks?: Record<string, string>;
  drawings: Drawing[];
};

export type Drawing = {
  id: string;
  symbol: string;
  kind: "h" | "trend" | "avwap";
  barSize: string;
  t1: number | null;
  p1: number;
  t2: number | null;
  p2: number | null;
};

export type Health = {
  ok: boolean;
  reason: string;
  rttMs: number | null;
  quoteAge: number | null;
  ackMs: number | null;
  ackMedianMs: number | null;
};

export type Reconcile = {
  time: number;
  when: string;
  account: string;
  items: { kind: string; symbol: string; ref: string; text: string }[];
};

export type PastOrder = WorkingOrder & { time: string; filled: number; fillPrice: number | null };

export type Guard = { locked: boolean; reason: string; dayR: number; losers: number; maxLossR: number; maxLosers: number };

export type AuditEntry = {
  id: number;
  ts: number;
  mode: string;
  kind: string;
  symbol: string;
  ref: string;
  message: string;
  data: Record<string, unknown>;
};

export type Sentiment = "positive" | "negative" | "neutral" | null;
export type NewsBrief = { id: string; time: number; title: string; publisher: string; sentiment: Sentiment };
export type NewsDetail = NewsBrief & { url: string; reason: string; tickers: string[] };
export type Events = { symbol: string; status: string; news: NewsBrief[] };

export type Settings = {
  tradingCapital: number;
  // Trading capital follows the account's cash balance instead of tradingCapital.
  capitalFromCash?: boolean;
  cash?: number;
  riskPct: number;
  maxPositionPct: number;
  orhStop: "lod" | "mid" | "l3" | "pct";
  // The "% of price" stop: 1 = 1% under the entry.
  stopPct?: number;
  balance: number;
  capitalUsed: number;
  rDollars: number;
  maxShares: number;
  maxNotional: number;
  confirmOrders: boolean;
  stopExt?: boolean;
  maxLossR: number;
  maxLosers: number;
  staleSeconds?: number;
  repeatSeconds?: number;
  // Armed opening-range entries: skip when the stop is further than this % under the trigger (0 = no limit),
  // cancel an unfilled one at this New York time (minutes after midnight, 0 = never), and cancel when the
  // range low breaks before the high (1 or 0).
  armMaxStopPct?: number;
  armCancelAt?: number;
  armCancelOnLow?: number;
  hotkeys?: Record<string, string>;
};

export type Daily = {
  adr: number | null;
  // Average high minus low over the same 20 sessions, in the symbol's own currency.
  adrDollars?: number | null;
  ema10: number | null;
  ema20: number | null;
  sma50: number | null;
  high52w: number | null;
  atr: number | null;
  low3: number | null;
};

export type TrailMode = "chandelier" | "atr" | "ma" | "vwap";
export type TrailState = {
  symbol: string;
  mode: TrailMode;
  length: number;
  mult: number;
  maKind: "ema" | "sma";
  level: number | null;
};

export type Preview = {
  type: "preview";
  key: string;
  action: string;
  ok: boolean;
  message: string;
  lines?: string[];
  shares?: number | null;
  notional?: number | null;
  pctAccount?: number | null;
  // Buy value as a share of trading capital (the max position base). pctAccount is of net liq.
  pctCapital?: number | null;
  risk?: number | null;
  riskR?: number | null;
  stopAdr?: number | null;
  entry?: number | null;
  stop?: number | null;
};

export type Tick = {
  type: "tick";
  quotes: Quote[];
  positions: Position[];
  account: Account;
  portfolio?: Portfolio;
  bars: LastBar[];
  tape: Print[];
  depth: { bids: DepthLevel[]; asks: DepthLevel[] };
};

export type BookMessage = Omit<DeskState, "panes"> & { type: "book"; bars: LastBar[] };

export type Ack = { type: "ack"; id: string; ok: boolean; message: string };

export type Pending = { id: string; label: string };

export const BAR_SIZES = [
  "1 min",
  "3 min",
  "5 min",
  "15 min",
  "30 min",
  "1 hour",
  "4 hour",
  "12 hour",
  "1 day",
  "1 week",
  "1 month",
];

export const RANGES = ["session", "5D", "15D", "1M", "6M", "1Y", "4Y", "5Y"];
