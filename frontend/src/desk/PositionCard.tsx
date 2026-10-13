import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import type { Daily, Position, Quote, TrailMode, TrailState, WorkingOrder } from "./types";
import { money, num, orderPrice, pct, px, signed, tone } from "./format";

export type TrailConfig = { mode: TrailMode | "off"; length: number; mult: number; maKind: "ema" | "sma" };

type Props = {
  symbol: string;
  quote: Quote | undefined;
  position: Position | undefined;
  orders: WorkingOrder[];
  daily: Daily;
  openingRange: { m1: number | null; m5: number | null };
  trail: TrailState | undefined;
  rDollars: number;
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
  onTrail: (config: TrailConfig) => void;
  preview: ReactNode;
  news: ReactNode;
  ready: boolean;
  locked: string;
};

type KeyProps = {
  action: string;
  // Entries stay off while the kill switch is on. Exits never do.
  entry?: boolean;
  label: string;
  sub?: string;
  keys?: string;
  kind?: string;
  disabled?: boolean;
  title?: string;
};

const TRAIL_DEFAULTS: Record<TrailMode, { length: number; mult: number }> = {
  chandelier: { length: 22, mult: 3 },
  atr: { length: 14, mult: 2 },
  ma: { length: 20, mult: 0 },
};

const KeyContext = createContext<{
  off: boolean;
  locked: string;
  onAction: (action: string) => void;
  onHover: (action: string | null) => void;
}>({
  off: true,
  locked: "",
  onAction: () => {},
  onHover: () => {},
});

function Key(key: KeyProps) {
  const desk = useContext(KeyContext);
  return (
    <button
      className={`btn ${key.kind ?? ""}`}
      title={key.entry && desk.locked ? desk.locked : key.title}
      disabled={desk.off || key.disabled || (key.entry && Boolean(desk.locked))}
      onClick={() => desk.onAction(key.action)}
      onMouseEnter={() => desk.onHover(key.action)}
      onMouseLeave={() => desk.onHover(null)}
      onFocus={() => desk.onHover(key.action)}
      onBlur={() => desk.onHover(null)}
    >
      <span>
        {key.label}
        {key.sub ? <span className="sub">{key.sub}</span> : null}
      </span>
      {key.keys ? <kbd>{key.keys}</kbd> : null}
    </button>
  );
}

export function PositionCard(props: Props) {
  const position = props.position;
  const flat = !position;
  const off = !props.ready;

  const flags: ReactNode[] = [];
  if (position?.belowEma10) flags.push(<span key="10" className="pill warn">Below 10 EMA</span>);
  if (position?.belowEma20) flags.push(<span key="20" className="pill warn">Below 20 EMA</span>);
  if (position && position.stop == null) flags.push(<span key="ns" className="pill warn">No stop</span>);
  if (props.trail) flags.push(<span key="tr" className="pill orh">Trailing · {trailName(props.trail)}</span>);

  return (
    <KeyContext.Provider value={{ off, locked: props.locked, onAction: props.onAction, onHover: props.onHover }}>
    <aside className="rail" id="position-card" tabIndex={-1}>
      <div className="preview-dock">{props.preview}</div>
      <div className="rail-section">
        <div className="position-head">
          <strong>{props.symbol}</strong>
          <span className={flat ? "pill" : "pill long"}>{flat ? "Flat" : `Long ${position.qty.toLocaleString("en-US")}`}</span>
          {position ? (
            <span className={`pnl-big ${tone(position.openPnl)}`}>{signed(position.openR)}R</span>
          ) : null}
        </div>
        {position ? (
          <dl className="stats">
            <Stat label="Open P&L" value={money(position.openPnl)} tone={tone(position.openPnl)} />
            <Stat label="Open %" value={pct(position.openPnlPct)} tone={tone(position.openPnlPct)} />
            <Stat label="Of account" value={num(position.pctAccount, 1, "%")} />
            <Stat label="Average" value={px(position.avgCost)} />
            <Stat label="Stop" value={px(position.stop)} />
            <Stat label="At risk" value={position.riskR == null ? "—" : `${money(position.riskDollars)} · ${num(position.riskR, 2)}R`} />
          </dl>
        ) : (
          <p className="quiet">No position. Entries are on; sell keys stay off.</p>
        )}
        {flags.length ? <div className="flags">{flags}</div> : null}
        <div className="context">
          <span>ADR <b>{num(props.daily.adr, 1, "%")}</b></span>
          <span>ATR <b>{px(props.daily.atr)}</b></span>
          <span>RVOL <b>{num(props.quote?.rvol, 2, "×")}</b></span>
          <span>Spread <b>{props.quote ? px(props.quote.ask - props.quote.bid) : "—"}</b></span>
        </div>
      </div>

      {props.news}


      <div className="rail-section">
        {props.locked ? <div className="lock-note">Entries locked for today. {props.locked}. Exits and stops still work.</div> : null}
        <div className="section-head">
          <h2>Breakout entry</h2>
          <span className="faint">1R = {money(props.rDollars)}</span>
        </div>
        <div className="grid-2">
          <Key entry action="buy_orh_1" label="ORH 1 min" sub={props.openingRange.m1 ? `over ${px(props.openingRange.m1)}` : "range not set"} keys="F8" kind="orh" />
          <Key entry action="buy_orh_5" label="ORH 5 min" sub={props.openingRange.m5 ? `over ${px(props.openingRange.m5)}` : "range not set"} keys="F9" kind="orh" />
        </div>
        <div className="grid-2" style={{ marginTop: 6 }}>
          <Key entry action="buy_100_lod" label="$100 · low" keys="Ctrl+2" kind="buy" />
          <Key entry action="buy_50_lod" label="$50 · low" keys="Ctrl+3" kind="buy" />
          <Key entry action="buy_100_mid" label="$100 · mid" keys="Ctrl+Y" kind="buy" />
          <Key entry action="buy_50_mid" label="$50 · mid" keys="F11" kind="buy" />
        </div>
      </div>

      <div className="rail-section">
        <h2 style={{ marginBottom: 8 }}>Stop</h2>
        <div className="grid-3">
          <Key action="stop_lod" label="Low" keys="Ctrl+7" kind="stop" disabled={flat} />
          <Key action="stop_be" label="Cost" keys="Ctrl+Z" kind="stop" disabled={flat} />
          <Key action="stop_mid" label="Mid" keys="Ctrl+X" kind="stop" disabled={flat} title="Midpoint of the day's range minus one cent" />
          <Key action="stop_ema10" label="10 EMA" sub={px(props.daily.ema10)} keys="Alt+1" kind="stop" disabled={flat} />
          <Key action="stop_ema20" label="20 EMA" sub={px(props.daily.ema20)} keys="Alt+2" kind="stop" disabled={flat} />
          <Key action="arm_move" label="Drag" sub="on chart" disabled={flat || !position?.stopOrderId} />
        </div>
        <TrailPanel trail={props.trail} daily={props.daily} disabled={off || flat} onTrail={props.onTrail} />
      </div>

      <div className="rail-section">
        <h2 style={{ marginBottom: 8 }}>Scale out</h2>
        <div className="grid-3">
          <Key action="trim_20" label="20%" kind="sell" disabled={flat} />
          <Key action="sell_33" label="33%" keys="Ctrl+5" kind="sell" disabled={flat} />
          <Key action="sell_50_last" label="50%" keys="Ctrl+6" kind="sell" disabled={flat} />
          <Key action="sell_70" label="70% + BE" keys="Ctrl+4" kind="sell" disabled={flat} title="Sell 70%, stop the rest at cost" />
          <Key action="sell_100" label="All · bid" kind="sell" disabled={flat} />
          <Key action="arm_trim" label="At click" sub="33%" disabled={flat} />
        </div>
      </div>

      <div className="rail-section">
        <h2 style={{ marginBottom: 8 }}>Ticket</h2>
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
        <details style={{ marginTop: 8 }}>
          <summary className="faint" style={{ cursor: "pointer", fontSize: 12 }}>More keys</summary>
          <div className="grid-2" style={{ marginTop: 8 }}>
            <Key entry action="buy" label="Buy · ask" kind="buy" />
            <Key entry action="pyramid" label="Add · ask" kind="buy" disabled={flat} />
            <Key entry action="buy_10" label="$10 · $1 stop" keys="Ctrl+P" kind="buy" />
            <Key entry action="freeroll" label="Freeroll add" keys="Ctrl+=" kind="buy" disabled={flat} />
            <Key entry action="test_open" label="Test at open" keys="F10" />
            <Key action="sell_50" label="50% · bid" kind="sell" disabled={flat} />
          </div>
        </details>
      </div>

      <div className="rail-section">
        <div className="section-head">
          <h2>Working</h2>
          {props.orders.length ? (
            <button className="btn ghost" style={{ minHeight: 24, padding: "2px 6px" }} disabled={off} onClick={() => props.onAction("cancel")}>
              Cancel all <kbd>Ctrl+C</kbd>
            </button>
          ) : null}
        </div>
        {props.orders.length === 0 ? <p className="quiet">No working orders.</p> : null}
        <ul className="orders">
          {props.orders.map((order) => (
            <li key={order.id} className={order.active ? "" : "waiting"} title={order.active ? order.status : "Waits for its entry to fill"}>
              <span className={`side ${order.side === "BUY" ? "up" : "down"}`}>{order.side}</span>
              <span className="grow">
                <span className="num">{order.qty}</span> {order.type} <span className="num">{px(orderPrice(order))}</span>
                <span className="faint"> · {order.label || order.tif}</span>
              </span>
              <button className="btn ghost" style={{ minHeight: 22, padding: "0 6px" }} onClick={() => props.onCancel(order.id)} disabled={off}>
                ✕
              </button>
            </li>
          ))}
        </ul>
      </div>
    </aside>
    </KeyContext.Provider>
  );
}

function Stat(props: { label: string; value: string; tone?: string }) {
  return (
    <div className="stat">
      <dt>{props.label}</dt>
      <dd className={props.tone}>{props.value}</dd>
    </div>
  );
}

function trailName(trail: TrailState): string {
  if (trail.mode === "chandelier") return `Chandelier ${trail.length}d · ${trail.mult}× ATR`;
  if (trail.mode === "atr") return `${trail.mult}× ATR`;
  return `${trail.length} ${trail.maKind.toUpperCase()}${trail.mult ? ` − ${trail.mult}× ATR` : ""}`;
}

function TrailPanel(props: {
  trail: TrailState | undefined;
  daily: Daily;
  disabled: boolean;
  onTrail: (config: TrailConfig) => void;
}) {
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
  return (
    <div style={{ marginTop: 12 }}>
      <div className="section-head">
        <span className="label">Trailing stop</span>
        <div className="seg" role="tablist" aria-label="Trail type">
          {(["chandelier", "atr", "ma"] as TrailMode[]).map((item) => (
            <button key={item} className={mode === item ? "on" : ""} onClick={() => pick(item)}>
              {item === "chandelier" ? "Chandelier" : item === "atr" ? "ATR" : "MA"}
            </button>
          ))}
        </div>
      </div>
      <div className="trail-row">
        {mode !== "atr" ? (
          <label className="field">
            <span>{mode === "ma" ? "Period" : "High of"}</span>
            <input className="num" inputMode="numeric" value={length} onChange={(event) => setLength(event.target.value)} />
          </label>
        ) : null}
        <label className="field">
          <span>{mode === "ma" ? "ATR cushion" : "ATR ×"}</span>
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
          <div className="field">
            <span>ATR 14</span>
            <span className="num" style={{ padding: "6px 0", textTransform: "none", letterSpacing: 0, color: "var(--text)" }}>
              {px(props.daily.atr)}
            </span>
          </div>
        )}
      </div>
      <div className="trail-status">
        {props.trail ? (
          <span>
            Level <b>{px(level)}</b>
            {level == null ? " · waiting on daily bars" : ""}
          </span>
        ) : (
          <span>Raises the stop only. Never lowers it.</span>
        )}
        <span style={{ display: "flex", gap: 6 }}>
          {props.trail ? (
            <button className="btn ghost" style={{ minHeight: 28 }} disabled={props.disabled} onClick={() => props.onTrail({ mode: "off", length: 0, mult: 0, maKind })}>
              Off
            </button>
          ) : null}
          <button
            className="btn stop"
            style={{ minHeight: 28 }}
            disabled={props.disabled}
            onClick={() => props.onTrail({ mode, length: Number(length) || TRAIL_DEFAULTS[mode].length, mult: Number(mult), maKind })}
          >
            {props.trail ? "Update" : "Start trail"}
          </button>
        </span>
      </div>
    </div>
  );
}
