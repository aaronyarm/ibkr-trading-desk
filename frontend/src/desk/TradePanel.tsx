import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { FitList } from "./fit";
import type { ArmedEntry, Daily, Position, Preview, Quote, TrailMode, TrailState, WorkingOrder } from "./types";
import { money, num, orderPrice, pct, px, signed, tone } from "./format";

export type TrailConfig = { mode: TrailMode | "off"; length: number; mult: number; maKind: "ema" | "sma" };
export type StopBasis = "lod" | "mid" | "l3" | "pct";
export type Entry = { kind: "market" | "moo" | "orh1" | "orh5"; risk: "full" | "half"; basis: StopBasis };
export type TradeTab = "entry" | "manage" | "trail" | "ticket";

const ENTRY_KEY = "desk.entry.v1";
const TAB_KEY = "desk.tradeTab.v1";
export const DEFAULT_ENTRY: Entry = { kind: "market", risk: "full", basis: "lod" };

const TRAIL_DEFAULTS: Record<TrailMode, { length: number; mult: number }> = {
  chandelier: { length: 22, mult: 3 },
  atr: { length: 14, mult: 2 },
  ma: { length: 20, mult: 0 },
  vwap: { length: 22, mult: 0 },
};

const BASIS_LABEL: Record<StopBasis, string> = {
  lod: "Low of day − 1¢",
  mid: "Half the day's range − 1¢",
  l3: "3-day low − 1¢",
  pct: "% of price",
};

// Stops each entry offers. ORH keeps its saved setting; the open has no regular-hours range yet.
const BASES: Record<Entry["kind"], StopBasis[]> = {
  market: ["lod", "mid", "l3", "pct"],
  moo: ["pct", "l3"],
  orh1: ["lod", "mid", "l3", "pct"],
  orh5: ["lod", "mid", "l3", "pct"],
};

/** The stop an entry really uses: a saved choice the entry does not offer falls back to its first. */
export function entryBasis(entry: Entry, orhStop: StopBasis): StopBasis {
  if (entry.kind === "orh1" || entry.kind === "orh5") return orhStop;
  return BASES[entry.kind].includes(entry.basis) ? entry.basis : BASES[entry.kind][0];
}

/** The hotkey action an entry setup stands for. */
export function entryAction(entry: Entry): string {
  const half = entry.risk === "half" ? "_50" : "";
  if (entry.kind === "orh1") return `buy_orh_1${half}`;
  if (entry.kind === "orh5") return `buy_orh_5${half}`;
  return `${entry.kind === "moo" ? "moo" : "buy"}_${entry.risk === "half" ? "50" : "100"}_${entryBasis(entry, "lod")}`;
}

export function loadEntry(): Entry {
  try {
    const saved = JSON.parse(window.localStorage.getItem(ENTRY_KEY) ?? "null");
    if (!saved) return DEFAULT_ENTRY;
    const kind = ["market", "moo", "orh1", "orh5"].includes(saved.kind) ? saved.kind : "market";
    const risk = saved.risk === "half" ? "half" : "full";
    const basis = ["lod", "mid", "l3", "pct"].includes(saved.basis) ? saved.basis : "lod";
    return { kind, risk, basis };
  } catch {
    return DEFAULT_ENTRY;
  }
}

export function saveEntry(entry: Entry): void {
  try {
    window.localStorage.setItem(ENTRY_KEY, JSON.stringify(entry));
  } catch {
    // A remembered setup is a convenience only.
  }
}

function loadTab(): TradeTab {
  try {
    const saved = window.localStorage.getItem(TAB_KEY);
    return saved === "manage" || saved === "trail" || saved === "ticket" ? saved : "entry";
  } catch {
    return "entry";
  }
}

type Props = {
  symbol: string;
  quote: Quote | undefined;
  position: Position | undefined;
  orders: WorkingOrder[];
  daily: Daily;
  openingRange: { m1: number | null; m5: number | null };
  trail: TrailState | undefined;
  rDollars: number;
  orhStop: StopBasis;
  stopPct: number;
  onStopPct: (value: number) => void;
  confirmOrders: boolean;
  keys: Record<string, string>;
  entry: Entry;
  setEntry: (entry: Entry) => void;
  entryPreview: Preview | null;
  onEntry: () => void;
  // Opening-range entries armed before the range exists, for every symbol.
  armedEntries: ArmedEntry[];
  canArm: boolean;
  live: boolean;
  onArm: (minutes: 1 | 5, size: "100" | "50") => void;
  onDisarm: (id: number) => void;
  onArmClear: () => void;
  onSymbol?: (symbol: string) => void;
  shares: string;
  price: string;
  side: "BUY" | "SELL";
  orderType: "MKT" | "LMT" | "STP";
  setShares: (value: string) => void;
  setPrice: (value: string) => void;
  setSide: (value: "BUY" | "SELL") => void;
  setOrderType: (value: "MKT" | "LMT" | "STP") => void;
  onAction: (action: string) => void;
  onHover: (action: string | null) => void;
  onManual: () => void;
  onCancel: (id: string) => void;
  // Trade risk to stops now, in R (core holdings excluded). Null when unknown.
  tradeRiskR: number | null;
  onCore: (on: boolean) => void;
  onTrail: (config: TrailConfig) => void;
  onOrhStop: (basis: StopBasis) => void;
  preview: ReactNode;
  ready: boolean;
  locked: string;
  buttons?: ReactNode;
};

const KeyContext = createContext<{
  off: boolean;
  locked: string;
  keys: Record<string, string>;
  onAction: (action: string) => void;
  onHover: (action: string | null) => void;
}>({ off: true, locked: "", keys: {}, onAction: () => {}, onHover: () => {} });

type KeyProps = {
  action: string;
  // Entries stay off while the kill switch is on. Exits never do.
  entry?: boolean;
  label: string;
  sub?: string;
  kind?: string;
  disabled?: boolean;
  title?: string;
};

function Key(key: KeyProps) {
  const desk = useContext(KeyContext);
  const combo = desk.keys[key.action];
  return (
    <button
      className={`key ${key.kind ?? ""}`}
      title={key.entry && desk.locked ? desk.locked : key.title}
      disabled={desk.off || key.disabled || (key.entry && Boolean(desk.locked))}
      onClick={() => desk.onAction(key.action)}
      onMouseEnter={() => desk.onHover(key.action)}
      onMouseLeave={() => desk.onHover(null)}
      onFocus={() => desk.onHover(key.action)}
      onBlur={() => desk.onHover(null)}
    >
      <span className="key-label">{key.label}</span>
      <span className="key-meta">
        {key.sub ? <span className="key-sub">{key.sub}</span> : null}
        {combo ? <kbd>{combo}</kbd> : null}
      </span>
    </button>
  );
}

export function TradePanel(props: Props) {
  const position = props.position;
  const flat = !position;
  const off = !props.ready;
  const [tab, setTabState] = useState<TradeTab>(loadTab);
  const setTab = (next: TradeTab) => {
    setTabState(next);
    try {
      window.localStorage.setItem(TAB_KEY, next);
    } catch {
      // A remembered tab is a convenience only.
    }
  };
  // Lead with the useful tab: Entry when flat, Manage once shares are held. Runs when the symbol or
  // the holding changes, so a tab picked by hand stays until then. Ticket is never taken away.
  useEffect(() => {
    setTabState((current) => {
      if (flat && (current === "manage" || current === "trail")) return "entry";
      if (!flat && current === "entry") return "manage";
      return current;
    });
  }, [props.symbol, flat]);

  const quote = props.quote;
  const stops: Record<StopBasis, number | null> = {
    lod: quote && quote.low > 0 ? quote.low - 0.01 : null,
    mid: quote && quote.low > 0 && quote.high > 0 ? (quote.high + quote.low) / 2 - 0.01 : null,
    l3: props.daily.low3 ? props.daily.low3 - 0.01 : null,
    pct: quote && quote.ask > 0 && props.stopPct > 0 ? quote.ask * (1 - props.stopPct / 100) : null,
  };
  const flags: ReactNode[] = [];
  if (position?.belowEma10) flags.push(<span key="10" className="pill warn">&lt; 10 EMA</span>);
  if (position?.belowEma20) flags.push(<span key="20" className="pill warn">&lt; 20 EMA</span>);
  if (props.trail) flags.push(<span key="tr" className="pill orh" title={trailName(props.trail)}>Trailing</span>);

  return (
    <KeyContext.Provider value={{ off, locked: props.locked, keys: props.keys, onAction: props.onAction, onHover: props.onHover }}>
      <aside className="trade" id="position-card" tabIndex={-1} aria-label="Trade">
        <div className="preview-dock">{props.preview}</div>

        <section className="pos-summary" aria-label={`${props.symbol} position`}>
          <div className="pos-title">
            <strong>{props.symbol}</strong>
            <span className={flat ? "pill" : position.qty < 0 ? "pill warn" : "pill long"}>
              {flat ? "Flat" : position.qty < 0 ? `Short ${Math.abs(position.qty).toLocaleString("en-US")}` : `Long ${position.qty.toLocaleString("en-US")}`}
            </span>
            {flags}
            {position ? (
              position.stop == null ? (
                <span className="pill bad" title="No protective stop is working for this position">No stop</span>
              ) : position.uncovered && !position.core ? (
                <span className="pill bad" title={`The working stops cover only part of the position: ${position.uncovered} of ${position.qty} shares have none`}>
                  {position.uncovered} sh no stop
                </span>
              ) : (
                <span className="protected" title={`Protective stop at ${px(position.stop)}`}>
                  <Shield /> {position.breakeven ? ((position.lockedR ?? 0) > 0.004 ? `Locked +${num(position.lockedR, 1)}R` : "Breakeven") : "Protected"}
                </span>
              )
            ) : null}
          </div>
          {position ? (
            <>
              <div className="pos-pnl">
                <strong className={`num ${tone(position.openPnl)}`}>{signedMoney(position.openPnl)}</strong>
                <span className={`num ${tone(position.openR)}`}>{signed(position.openR)}R</span>
              </div>
              <dl className="pos-grid">
                <Fact label="Avg cost" value={px(position.avgCost)} />
                <Fact label="Stop" value={px(position.stop)} tone="stopc" />
                <Fact
                  label="Stop %"
                  value={stopPctLabel(position.stopPct)}
                  tone={position.stopPct != null && position.stopPct <= 0 ? "up" : undefined}
                  title="Stop distance from your average cost. $100 cost with a $99 stop is 1%."
                />
                <Fact label="Open %" value={pct(position.openPnlPct)} tone={tone(position.openPnlPct)} />
                <Fact label="Account" value={num(position.pctAccount, 1, "%")} />
                <Fact
                  label="In trade"
                  value={position.daysHeld == null ? "—" : `Day ${position.daysHeld}`}
                  title={position.openedDay ? `Opened ${position.openedDay}. The entry day is day 1.` : undefined}
                />
                <Fact label="Risk" value={position.riskR == null ? "—" : `${num(position.riskR, 2)}R`} title={money(position.riskDollars)} />
              </dl>
            </>
          ) : (
            <p className="pos-flat">No position. Plan an entry below.</p>
          )}
          <div className="context">
            <span>ADR <b>{num(props.daily.adr, 1, "%")}</b></span>
            <span>ATR <b>{px(props.daily.atr)}</b></span>
            <span>RVOL <b>{num(quote?.rvol, 2, "×")}</b></span>
            <span>Sprd <b>{quote ? px(quote.ask - quote.bid) : "—"}</b></span>
            <span>3D low <b>{px(props.daily.low3)}</b></span>
          </div>
          {props.locked ? <div className="lock-note">Entries locked today. {props.locked}. Exits and stops still work.</div> : null}
        </section>

        <div className="trade-tabs" role="tablist" aria-label="Trade action">
          {(
            [
              ["entry", "Entry"],
              ["manage", "Manage"],
              ["trail", "Trail"],
              ["ticket", "Ticket"],
            ] as [TradeTab, string][]
          ).map(([item, label]) => (
            <button key={item} role="tab" aria-selected={tab === item} className={tab === item ? "on" : ""} onClick={() => setTab(item)}>
              {label}
              {item === "manage" && props.orders.length ? <span className="count">{props.orders.length}</span> : null}
              {item === "trail" && props.trail ? <span className="count on-dot" /> : null}
            </button>
          ))}
        </div>

        <div className="trade-body">
          {tab === "entry" ? (
            <EntryPanel
              symbol={props.symbol}
              entry={props.entry}
              setEntry={props.setEntry}
              preview={props.entryPreview}
              rDollars={props.rDollars}
              orhStop={props.orhStop}
              onOrhStop={props.onOrhStop}
              stopPct={props.stopPct}
              onStopPct={props.onStopPct}
              openingRange={props.openingRange}
              stops={stops}
              keys={props.keys}
              confirmOrders={props.confirmOrders}
              disabled={off || Boolean(props.locked)}
              disabledWhy={off ? "Orders are off until the book syncs" : props.locked}
              onEntry={props.onEntry}
              tradeRiskR={props.tradeRiskR}
              armedEntries={props.armedEntries}
              canArm={props.canArm}
              live={props.live}
              locked={props.locked}
              onArm={props.onArm}
              onDisarm={props.onDisarm}
              onArmClear={props.onArmClear}
              onSymbol={props.onSymbol}
            />
          ) : null}

          {tab === "manage" ? (
            <>
              <Group
                title="Move the stop"
                aside={
                  <button className="link" disabled={off || flat || !position?.stopOrderId} onClick={() => props.onAction("arm_move")}>
                    Drag on chart
                  </button>
                }
              >
                <Key
                  action="stop_be"
                  label="Breakeven"
                  sub={px(position?.avgCost ?? null)}
                  kind="stop"
                  disabled={flat}
                  title="Move the stop to your average cost. Price has to be above cost."
                />
                <Key action="stop_lod" label="Low of day" sub={px(stops.lod)} kind="stop" disabled={flat} />
                <Key action="stop_mid" label="Half range" sub={px(stops.mid)} kind="stop" disabled={flat} title="Half the day's range, one cent under" />
                <Key action="stop_l3" label="3-day low" sub={px(stops.l3)} kind="stop" disabled={flat} title="Lowest low of the last three sessions, today included" />
              </Group>
              <Group title="Scale out">
                <Key action="trim_20" label="20%" kind="sell" disabled={flat} />
                <Key action="sell_33" label="33%" kind="sell" disabled={flat} />
                <Key action="sell_50_last" label="50%" kind="sell" disabled={flat} />
                <Key action="sell_70" label="70% + BE" kind="sell" disabled={flat} title="Sell 70%, stop the rest at cost" />
                <Key action="sell_100" label="All" sub="use Flatten" kind="sell" disabled title="Turned off. Use Flatten to sell everything." />
                <Key action="arm_trim" label="At click" sub="33%" disabled={flat} />
              </Group>
              {position ? (
                <label className="core-toggle" title="A long-term holding with no stop by design. Core holdings get no stop warnings and stay out of trade risk and exposure.">
                  <input type="checkbox" checked={Boolean(position.core)} onChange={(event) => props.onCore(event.target.checked)} />
                  <span>
                    Long-term (core) holding
                    <span className="faint">No stop warnings; left out of trade risk</span>
                  </span>
                </label>
              ) : null}
              {props.buttons}
              <div className="working">
                <div className="section-head">
                  <span className="label">Working {props.symbol}</span>
                  {props.orders.length ? (
                    <button className="link" disabled={off} onClick={() => props.onAction("cancel")}>
                      Cancel all {props.keys.cancel ? <kbd>{props.keys.cancel}</kbd> : null}
                    </button>
                  ) : null}
                </div>
                <FitList items={props.orders} rowHeight={30} empty={<p className="quiet">No working orders.</p>}>
                  {(visible) => (
                    <ul className="orders">
                      {visible.map((order) => (
                        <li key={order.id} className={order.active ? "" : "waiting"} title={order.active ? order.status : "Waits for its entry to fill"}>
                          <span className={`side ${order.side === "BUY" ? "up" : "down"}`}>{order.side}</span>
                          <span className="grow">
                            <span className="num">{order.qty}</span> {order.type} <span className="num">{px(orderPrice(order))}</span>
                            <span className="faint"> · {order.label || order.tif}</span>
                          </span>
                          <button className="x" onClick={() => props.onCancel(order.id)} disabled={off} aria-label={`Cancel ${order.side} ${order.qty} ${order.type}`}>
                            ✕
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                </FitList>
              </div>
            </>
          ) : null}

          {tab === "trail" ? <TrailPanel trail={props.trail} daily={props.daily} vwap={props.quote?.vwap ?? null} disabled={off || flat} onTrail={props.onTrail} /> : null}

          {tab === "ticket" ? (
            <>
              <form
                className="ticket"
                onSubmit={(event) => {
                  event.preventDefault();
                  props.onManual();
                }}
              >
                <select aria-label="Side" value={props.side} onChange={(event) => props.setSide(event.target.value as "BUY" | "SELL")}>
                  <option>BUY</option>
                  <option>SELL</option>
                </select>
                <input className="num" aria-label="Shares" inputMode="numeric" placeholder="Shares" value={props.shares} onChange={(event) => props.setShares(event.target.value)} />
                <select aria-label="Order type" value={props.orderType} onChange={(event) => props.setOrderType(event.target.value as "MKT" | "LMT" | "STP")}>
                  <option>LMT</option>
                  <option>MKT</option>
                  <option>STP</option>
                </select>
                <input
                  className="num"
                  aria-label="Price"
                  inputMode="decimal"
                  placeholder={props.orderType === "STP" ? "Trigger" : "Price"}
                  disabled={props.orderType === "MKT"}
                  value={props.price}
                  onChange={(event) => props.setPrice(event.target.value)}
                />
                <button
                  className={`btn ${props.side === "BUY" ? "buy" : "sell"}`}
                  type="submit"
                  disabled={off || (props.side === "BUY" && Boolean(props.locked))}
                  title={props.side === "BUY" && props.locked ? props.locked : undefined}
                >
                  {props.side === "BUY" ? "Buy" : "Sell"} {props.shares || 0} {props.symbol} {props.orderType === "STP" ? "stop" : props.orderType.toLowerCase()}
                </button>
              </form>
              <Group title="More keys">
                <Key entry action="buy" label="Buy" sub="ask" kind="buy" />
                <Key entry action="pyramid" label="Add" sub="ask" kind="buy" disabled={flat} />
                <Key entry action="buy_10" label="$10" sub="$1 stop" kind="buy" />
                <Key entry action="freeroll" label="Freeroll" kind="buy" disabled={flat} />
                <Key entry action="test_open" label="Test open" />
                <Key action="sell_50" label="50%" sub="bid" kind="sell" disabled={flat} />
              </Group>
            </>
          ) : null}
        </div>
      </aside>
    </KeyContext.Provider>
  );
}

function EntryPanel(props: {
  symbol: string;
  entry: Entry;
  setEntry: (entry: Entry) => void;
  preview: Preview | null;
  rDollars: number;
  orhStop: StopBasis;
  onOrhStop: (basis: StopBasis) => void;
  stopPct: number;
  onStopPct: (value: number) => void;
  openingRange: { m1: number | null; m5: number | null };
  stops: Record<StopBasis, number | null>;
  keys: Record<string, string>;
  confirmOrders: boolean;
  disabled: boolean;
  disabledWhy: string;
  onEntry: () => void;
  tradeRiskR: number | null;
  armedEntries: ArmedEntry[];
  canArm: boolean;
  live: boolean;
  locked: string;
  onArm: (minutes: 1 | 5, size: "100" | "50") => void;
  onDisarm: (id: number) => void;
  onArmClear: () => void;
  onSymbol?: (symbol: string) => void;
}) {
  const { entry, setEntry } = props;
  const orh = entry.kind === "orh1" || entry.kind === "orh5";
  const minutes: 1 | 5 = entry.kind === "orh1" ? 1 : 5;
  // On live, arming is the confirm for an order that goes out by itself: it takes a second press.
  const [armAsk, setArmAsk] = useState(false);
  const arming = orh && (entry.kind === "orh1" ? props.openingRange.m1 : props.openingRange.m5) == null;
  useEffect(() => setArmAsk(false), [props.symbol, entry.kind, entry.risk]);
  const moo = entry.kind === "moo";
  const risk = entry.risk;
  const basis = entryBasis(entry, props.orhStop);
  // A % that is not one of the presets is a custom one, typed in the field under the picker.
  const [customPick, setCustomPct] = useState(false);
  const customPct = customPick || !PCT_PRESETS.includes(props.stopPct);
  // The price the % stop is taken from (the ask), recovered from the page's own % stop level.
  const orhLevel = entry.kind === "orh1" ? props.openingRange.m1 : entry.kind === "orh5" ? props.openingRange.m5 : null;
  // For a breakout the % is taken from the trigger, one cent over the opening range high.
  const pctRef = orh
    ? orhLevel != null
      ? orhLevel + 0.01
      : null
    : props.stops.pct != null && props.stopPct < 100
      ? props.stops.pct / (1 - props.stopPct / 100)
      : null;
  const action = entryAction(entry);
  const combo = props.keys[action];
  const p = props.preview;
  const failed = p != null && !p.ok;
  const budget = risk === "half" ? props.rDollars / 2 : props.rDollars;
  const budgetR = risk === "half" ? 0.5 : 1;
  const stop = p?.ok && p.stop != null ? p.stop : orh && basis === "pct" ? (pctRef != null ? pctRef * (1 - props.stopPct / 100) : null) : props.stops[basis];
  const fill = p?.ok && p.riskR != null ? Math.min(100, Math.max(0, (p.riskR / budgetR) * 100)) : 0;

  return (
    <div className="entry">
      <div className="entry-head">
        <h2>Entry setup</h2>
        <span className="faint">1R = {money(props.rDollars).replace(".00", "")}</span>
      </div>

      <label className="field-label" htmlFor="entry-kind">
        Entry
      </label>
      <select id="entry-kind" value={entry.kind} onChange={(event) => setEntry({ ...entry, kind: event.target.value as Entry["kind"] })}>
        <option value="market">Buy now at the ask</option>
        <option value="moo">Buy at the open (market-on-open)</option>
        <option value="orh1">Breakout over the 1-min opening range{props.openingRange.m1 ? ` (${px(props.openingRange.m1)})` : ""}</option>
        <option value="orh5">Breakout over the 5-min opening range{props.openingRange.m5 ? ` (${px(props.openingRange.m5)})` : ""}</option>
      </select>

      <div className="field-line">
        <span className="field-label">Risk</span>
        <b className="num">{money(budget)}</b>
      </div>
      <div className="risk-toggle" role="group" aria-label="Risk budget">
        {(["half", "full"] as const).map((item) => (
          <button
            key={item}
            aria-pressed={risk === item}
            className={risk === item ? "on" : ""}
            onClick={() => setEntry({ ...entry, risk: item })}
          >
            {item === "half" ? "½R" : "1R"} <span className="num">{money(item === "half" ? props.rDollars / 2 : props.rDollars).replace(".00", "")}</span>
          </button>
        ))}
      </div>

      <label className="field-label" htmlFor="entry-stop">
        Protective stop{orh ? " (saved for breakouts)" : ""}
      </label>
      <select
        id="entry-stop"
        value={basis === "pct" ? (customPct ? "pct" : `pct:${props.stopPct}`) : basis}
        onChange={(event) => {
          const value = event.target.value;
          if (value.startsWith("pct:")) {
            const pct = Number(value.slice(4));
            setCustomPct(false);
            if (pct !== props.stopPct) props.onStopPct(pct);
            if (orh) props.onOrhStop("pct");
            else setEntry({ ...entry, basis: "pct" });
            return;
          }
          if (value === "pct") setCustomPct(true);
          const next = value as StopBasis;
          if (orh) props.onOrhStop(next);
          else setEntry({ ...entry, basis: next });
        }}
      >
        {BASES[entry.kind].flatMap((item) =>
          item === "pct"
            ? [
                ...PCT_PRESETS.map((pct) => (
                  <option key={`pct:${pct}`} value={`pct:${pct}`}>
                    {pct}% of price{pctRef ? `  ·  ${px(pctRef * (1 - pct / 100))}` : ""}
                  </option>
                )),
                <option key="pct" value="pct">
                  Custom % of price{customPct ? ` (${num(props.stopPct, 2)}%)` : ""}
                </option>,
              ]
            : [
                <option key={item} value={item}>
                  {/* Before the range exists, low of day and half range mean the range's own: no price yet. */}
                  {arming && (item === "lod" || item === "mid") ? ARM_BASIS[item] : BASIS_LABEL[item]}
                  {props.stops[item] != null && !(arming && (item === "lod" || item === "mid")) ? `  ·  ${px(props.stops[item])}` : ""}
                </option>,
              ],
        )}
      </select>
      {basis === "pct" && customPct ? <PctField value={props.stopPct} onCommit={props.onStopPct} /> : null}

      <div className="order-preview" aria-live="polite">
        <div className="entry-head">
          <h3>Order preview</h3>
          <span className="faint">{arming ? "Sent when the range is set" : orh ? `Buy stop over ${px(orhLevel)}` : moo ? "Market-on-open" : "Buy limit at the ask"}</span>
        </div>
        {orh && orhLevel == null ? (
          <div className="arm-note">
            <p>
              The {minutes} min range is not set yet. <b>Arm</b> this entry and the desk sends it the moment the range is complete: a buy
              stop one cent over the range high, {ARM_STOP[basis]}, sized to {risk === "half" ? "½R" : "1R"}.
            </p>
            <p className="faint">
              Shares are set then, from the real range. Skipped if the range is wider than your limit; cancelled if the range low breaks
              first or it is still unfilled at your cancel time (Settings).
            </p>
          </div>
        ) : failed ? (
          <p className="preview-error">{p.message}</p>
        ) : (
          <>
            <div className="quantity">
              <strong className="num">{p?.ok && p.shares != null ? p.shares.toLocaleString("en-US") : "—"}</strong>
              <span>
                shares of <b>{props.symbol}</b>
              </span>
            </div>
            <dl className="preview-grid">
              <div>
                <dt title={moo ? "The open price is unknown; size and risk use the ask now" : undefined}>{orh ? "Trigger" : moo ? "Entry (est.)" : "Entry"}</dt>
                <dd className="num">{px(p?.ok ? p.entry : null)}</dd>
              </div>
              <div>
                <dt>Stop</dt>
                <dd className="num stopc">{px(stop)}</dd>
              </div>
              <div>
                <dt>Position value</dt>
                <dd className="num">
                  {money(p?.ok ? p.notional : null)}
                  {p?.ok && (p.pctCapital ?? p.pctAccount) != null ? (
                    <span
                      className="faint"
                      title={`${p.pctCapital != null ? "Of trading capital, the base for max position %. " : ""}Of net liq: ${num(p.pctAccount, 1, "%")}`}
                    >
                      {" "}
                      · {num(p.pctCapital ?? p.pctAccount, 1, "%")}
                    </span>
                  ) : null}
                </dd>
              </div>
              <div>
                <dt>Risk to stop</dt>
                <dd className="num">
                  {money(p?.ok ? p.risk : null)} <span className="r-chip">{num(p?.ok ? p.riskR : null, 2, "R")}</span>
                </dd>
              </div>
              <div>
                <dt title="Risk to the working stops across all your trades (core holdings left out) once this one is on. An estimate: a gap through a stop loses more.">Trade risk after</dt>
                <dd className="num">{num(p?.ok && p.riskR != null && props.tradeRiskR != null ? props.tradeRiskR + p.riskR : null, 2, "R")}</dd>
              </div>
              <div>
                <dt title="Stop distance as a share of the entry price">Stop %</dt>
                <dd className="num">{num(p?.ok && p.entry && stop != null ? ((p.entry - stop) / p.entry) * 100 : null, 2, "%")}</dd>
              </div>
              <div>
                <dt title="Stop distance as a share of the average daily range">Stop / ADR</dt>
                <dd className={`num ${p?.ok && p.stopAdr != null && p.stopAdr > 1 ? "down" : ""}`}>{num(p?.ok ? p.stopAdr : null, 2, "×")}</dd>
              </div>
            </dl>
            <div className="risk-meter" title="Risk to the stop against the budget">
              <span style={{ width: `${fill}%` }} />
            </div>
            {moo ? (
              <p className="cap-note">Fills in the opening auction. Send by 9:28 New York. A gap up fills higher and risks more than shown.</p>
            ) : null}
            {p?.ok && p.riskR != null && p.riskR < budgetR * 0.9 ? (
              <p className="cap-note">Size capped by your position limits, so risk is under budget.</p>
            ) : null}
          </>
        )}
      </div>

      {/* Pinned to the bottom of the panel, so the send button never scrolls out of reach. */}
      <div className="entry-actions">
      {orh && orhLevel == null ? (
        <>
          <button
            className={`btn entry-go ${armAsk ? "buy" : "arm"}`}
            disabled={!props.canArm || Boolean(props.locked)}
            title={!props.canArm ? "Connect to Paper or Live to arm an entry" : props.locked || undefined}
            onClick={() => {
              if (props.live && !armAsk) {
                setArmAsk(true);
                return;
              }
              setArmAsk(false);
              props.onArm(minutes, risk === "half" ? "50" : "100");
            }}
          >
            <span>
              {armAsk ? "Confirm: arm" : "Arm"} {props.symbol} · {minutes} min · {risk === "half" ? "½R" : "1R"}
            </span>
          </button>
          <p className="entry-note">
            {props.live
              ? armAsk
                ? "Real money. Press again to arm: the order then goes out by itself, with no confirm card."
                : "Live: arming is your confirm. The order goes out by itself when the range is set."
              : "The order goes out by itself when the range is set."}
          </p>
        </>
      ) : (
        <>
          <button
            className="btn buy entry-go"
            disabled={props.disabled || failed}
            title={props.disabled ? props.disabledWhy : failed ? p.message : undefined}
            onClick={props.onEntry}
          >
            <span>
              Buy {p?.ok && p.shares != null ? p.shares.toLocaleString("en-US") : ""} {props.symbol}
            </span>
            {combo ? <kbd>{combo}</kbd> : null}
          </button>
          <p className="entry-note">
            {props.confirmOrders ? "Shows a confirm first. Turn that off in Settings." : "Sends on click. Size and stop come from the desk, as previewed."}
          </p>
        </>
      )}
      <ArmedList items={props.armedEntries} onDisarm={props.onDisarm} onClear={props.onArmClear} onSymbol={props.onSymbol} />
      </div>
    </div>
  );
}

/** The "% of price" stop size. Saved when the field is left or Enter is pressed. */
const PCT_PRESETS = [0.5, 1, 2];

function PctField(props: { value: number; onCommit: (value: number) => void }) {
  const [draft, setDraft] = useState(String(props.value));
  useEffect(() => setDraft(String(props.value)), [props.value]);
  const commit = () => {
    const value = Number(draft);
    if (Number.isFinite(value) && value > 0 && value <= 50 && value !== props.value) props.onCommit(value);
    else setDraft(String(props.value));
  };
  return (
    <>
      <div className="field-line">
        <label className="field-label" htmlFor="entry-stop-pct">
          Stop under the entry (%)
        </label>
        <input
          id="entry-stop-pct"
          className="num"
          inputMode="decimal"
          style={{ width: 72 }}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onBlur={commit}
          onKeyDown={(event) => {
            if (event.key === "Enter") (event.target as HTMLInputElement).blur();
          }}
        />
      </div>
    </>
  );
}

/** Stop distance from cost: "1.00%" at risk, "+0.50%" when the stop is over cost (locked in). */
// How an armed entry's stop reads for each saved ORH stop choice: taken from the range, not from the day.
const ARM_STOP: Record<StopBasis, string> = {
  lod: "stop one cent under the range low",
  mid: "stop one cent under the middle of the range",
  l3: "stop one cent under the 3-day low",
  pct: "stop your % under the trigger",
};

const ARM_BASIS: Record<"lod" | "mid", string> = { lod: "Range low − 1¢", mid: "Middle of the range − 1¢" };

const ARM_TONE: Record<ArmedEntry["status"], string> = {
  armed: "wait",
  sending: "wait",
  working: "on",
  filled: "on",
  cancelled: "off",
  ended: "off",
  skipped: "warn",
  refused: "warn",
  missed: "warn",
  failed: "warn",
  check: "warn",
};

function armDay(day: string): string {
  const at = new Date(`${day}T12:00:00Z`);
  return Number.isNaN(at.getTime()) ? day : at.toLocaleDateString("en-US", { timeZone: "UTC", weekday: "short", month: "short", day: "numeric" });
}

/** Every armed entry, on any symbol: what it is, where it stands, and a way to stop it. */
function ArmedList(props: { items: ArmedEntry[]; onDisarm: (id: number) => void; onClear: () => void; onSymbol?: (symbol: string) => void }) {
  if (!props.items.length) return null;
  const done = props.items.some((item) => !item.live);
  return (
    <div className="armed-list" aria-label="Armed entries">
      <div className="entry-head">
        <h3>Armed entries</h3>
        {done ? (
          <button className="link" onClick={props.onClear}>
            clear finished
          </button>
        ) : null}
      </div>
      <ul>
        {props.items.map((item) => (
          <li key={item.id} className={`armed-row ${ARM_TONE[item.status]}`} title={item.what}>
            <button className="armed-sym" onClick={() => props.onSymbol?.(item.symbol)}>
              {item.symbol}
            </button>
            <span className="armed-what num">
              {item.minutes}m · {item.size === "50" ? "½R" : "1R"} · {armDay(item.day)}
            </span>
            {item.live ? (
              <button className="armed-x" aria-label={`Cancel the armed ${item.symbol} entry`} title="Cancel this armed entry" onClick={() => props.onDisarm(item.id)}>
                ✕
              </button>
            ) : (
              <span />
            )}
            <span className="armed-status">
              <b>{item.status}</b>
              {item.text ? ` · ${item.text}` : ""}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function stopPctLabel(value: number | null | undefined): string {
  if (value == null) return "—";
  return value <= 0 ? `+${num(-value, 2, "%")}` : num(value, 2, "%");
}

function Group(props: { title: string; children: ReactNode; aside?: ReactNode }) {
  return (
    <div className="key-group">
      <div className="section-head" style={{ margin: 0 }}>
        <span className="label">{props.title}</span>
        {props.aside}
      </div>
      <div className="keys">{props.children}</div>
    </div>
  );
}

function Fact(props: { label: string; value: string; tone?: string; title?: string }) {
  return (
    <div title={props.title}>
      <dt>{props.label}</dt>
      <dd className={`num ${props.tone ?? ""}`}>{props.value}</dd>
    </div>
  );
}

function signedMoney(value: number): string {
  return value > 0 ? `+${money(value)}` : money(value);
}

export function Shield() {
  return (
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 3 5 6v6c0 4.4 3 7.6 7 9 4-1.4 7-4.6 7-9V6z" />
      <path d="m9 12 2 2 4-4" />
    </svg>
  );
}

function trailName(trail: TrailState): string {
  if (trail.mode === "chandelier") return `Chandelier ${trail.length}d · ${trail.mult}× ATR`;
  if (trail.mode === "atr") return `${trail.mult}× ATR`;
  if (trail.mode === "vwap") return `VWAP${trail.mult ? ` − ${trail.mult}× ATR` : ""}`;
  return `${trail.length} ${trail.maKind.toUpperCase()}${trail.mult ? ` − ${trail.mult}× ATR` : ""}`;
}

function TrailPanel(props: { trail: TrailState | undefined; daily: Daily; vwap: number | null; disabled: boolean; onTrail: (config: TrailConfig) => void }) {
  const [mode, setMode] = useState<TrailMode>(props.trail?.mode ?? "chandelier");
  const [length, setLength] = useState(String(props.trail?.length ?? 22));
  const [mult, setMult] = useState(String(props.trail?.mult ?? 3));
  const [maKind, setMaKind] = useState<"ema" | "sma">(props.trail?.maKind ?? "ema");
  const trailKey = props.trail ? `${props.trail.symbol}|${props.trail.mode}|${props.trail.length}|${props.trail.mult}|${props.trail.maKind}` : "";

  // Follow the saved trail when the symbol or the saved settings change.
  useEffect(() => {
    if (!props.trail) return;
    setMode(props.trail.mode);
    setLength(String(props.trail.length));
    setMult(String(props.trail.mult));
    setMaKind(props.trail.maKind);
  }, [trailKey]); // eslint-disable-line react-hooks/exhaustive-deps

  function pick(next: TrailMode) {
    setMode(next);
    setLength(String(TRAIL_DEFAULTS[next].length));
    setMult(String(TRAIL_DEFAULTS[next].mult));
  }

  const level = props.trail?.level;
  const explain =
    mode === "chandelier"
      ? "Highest high of the last N days, minus k × ATR."
      : mode === "atr"
        ? "Last price minus k × ATR."
        : mode === "vwap"
          ? "Today's VWAP, minus an optional ATR cushion. Moves only in regular hours (9:30 to the close)."
          : "A daily moving average, minus an optional ATR cushion.";
  return (
    <div className="trail">
      <div className="seg wide" role="tablist" aria-label="Trail type">
        {(["chandelier", "atr", "ma", "vwap"] as TrailMode[]).map((item) => (
          <button key={item} className={mode === item ? "on" : ""} onClick={() => pick(item)}>
            {item === "chandelier" ? "Chandelier" : item === "atr" ? "ATR" : item === "ma" ? "Moving avg" : "VWAP"}
          </button>
        ))}
      </div>
      <p className="quiet">{explain}</p>
      <div className="trail-row">
        {mode !== "atr" && mode !== "vwap" ? (
          <label className="field">
            <span>{mode === "ma" ? "Period" : "High of (days)"}</span>
            <input className="num" inputMode="numeric" value={length} onChange={(event) => setLength(event.target.value)} />
          </label>
        ) : null}
        <label className="field">
          <span>{mode === "ma" || mode === "vwap" ? "ATR cushion" : "ATR ×"}</span>
          <input className="num" inputMode="decimal" value={mult} onChange={(event) => setMult(event.target.value)} />
        </label>
        {mode === "ma" ? (
          <label className="field">
            <span>Average</span>
            <select value={maKind} onChange={(event) => setMaKind(event.target.value as "ema" | "sma")}>
              <option value="ema">EMA</option>
              <option value="sma">SMA</option>
            </select>
          </label>
        ) : (
          <>
            {mode === "vwap" ? (
              <div className="field">
                <span>VWAP</span>
                <span className="num field-value">{px(props.vwap)}</span>
              </div>
            ) : null}
            <div className="field">
              <span>ATR 14</span>
              <span className="num field-value">{px(props.daily.atr)}</span>
            </div>
          </>
        )}
      </div>
      <div className="trail-status">
        {props.trail ? (
          <span>
            {trailName(props.trail)} · level <b>{px(level)}</b>
            {level == null ? (props.trail.mode === "vwap" ? " · waiting on VWAP (regular hours only)" : " · waiting on daily bars") : ""}
          </span>
        ) : (
          <span>Raises the stop only. Never lowers it.</span>
        )}
      </div>
      <div className="trail-actions">
        {props.trail ? (
          <button className="btn ghost" disabled={props.disabled} onClick={() => props.onTrail({ mode: "off", length: 0, mult: 0, maKind })}>
            Turn off
          </button>
        ) : null}
        <button
          className="btn stop"
          disabled={props.disabled}
          onClick={() => props.onTrail({ mode, length: Number(length) || TRAIL_DEFAULTS[mode].length, mult: Number(mult), maKind })}
        >
          {props.trail ? "Update trail" : "Start trail"}
        </button>
      </div>
      {props.disabled ? <p className="quiet">Needs an open position.</p> : null}
    </div>
  );
}
