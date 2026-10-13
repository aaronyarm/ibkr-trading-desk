import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { FitList } from "./fit";
import { SENTIMENT_COLOR, ago } from "./news";
import type { Daily, NewsBrief, Position, Quote, TrailMode, TrailState, WorkingOrder } from "./types";
import { money, num, orderPrice, pct, px, signed, tone } from "./format";

export type TrailConfig = { mode: TrailMode | "off"; length: number; mult: number; maKind: "ema" | "sma" };
type RailTab = "trade" | "trail" | "ticket" | "news";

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
  news: NewsBrief[];
  newsStatus: string;
  onNewsAll: () => void;
  onNewsGoto: (time: number) => void;
  ready: boolean;
  locked: string;
  orhStop: "lod" | "mid" | "l3";
  onOrhStop: (basis: "lod" | "mid" | "l3") => void;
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
const TAB_KEY = "desk.railTab.v1";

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
        {key.keys ? <kbd>{key.keys}</kbd> : null}
      </span>
    </button>
  );
}

function loadTab(): RailTab {
  try {
    const saved = window.localStorage.getItem(TAB_KEY);
    return saved === "trail" || saved === "ticket" || saved === "news" ? saved : "trade";
  } catch {
    return "trade";
  }
}

export function PositionCard(props: Props) {
  const position = props.position;
  const flat = !position;
  const off = !props.ready;
  const [tab, setTabState] = useState<RailTab>(loadTab);
  const setTab = (next: RailTab) => {
    setTabState(next);
    try {
      window.localStorage.setItem(TAB_KEY, next);
    } catch {
      // A remembered tab is a convenience only.
    }
  };

  const flags: ReactNode[] = [];
  if (position?.belowEma10) flags.push(<span key="10" className="pill warn">&lt; 10 EMA</span>);
  if (position?.belowEma20) flags.push(<span key="20" className="pill warn">&lt; 20 EMA</span>);
  if (position && position.stop == null) flags.push(<span key="ns" className="pill warn">No stop</span>);
  if (props.trail) flags.push(<span key="tr" className="pill orh" title={trailName(props.trail)}>Trailing</span>);
  const today = props.news.filter((item) => Date.now() / 1000 - item.time < 86400).length;
  // The three stop levels, one cent under, as the desk will place them.
  const quote = props.quote;
  const stopLod = quote && quote.low > 0 ? quote.low - 0.01 : null;
  const stopMid = quote && quote.low > 0 && quote.high > 0 ? (quote.high + quote.low) / 2 - 0.01 : null;
  const stopL3 = props.daily.low3 ? props.daily.low3 - 0.01 : null;

  return (
    <KeyContext.Provider value={{ off, locked: props.locked, onAction: props.onAction, onHover: props.onHover }}>
      <aside className="rail" id="position-card" tabIndex={-1}>
        <div className="preview-dock">{props.preview}</div>

        <div className="rail-top">
          <div className="position-head">
            <strong>{props.symbol}</strong>
            <span className={flat ? "pill" : "pill long"}>{flat ? "Flat" : `Long ${position.qty.toLocaleString("en-US")}`}</span>
            {flags}
            {position ? <span className={`pnl-big ${tone(position.openPnl)}`}>{signed(position.openR)}R</span> : null}
          </div>
          {position ? (
            <dl className="stats">
              <Stat label="Open" value={money(position.openPnl)} tone={tone(position.openPnl)} />
              <Stat label="Open %" value={pct(position.openPnlPct)} tone={tone(position.openPnlPct)} />
              <Stat label="Acct" value={num(position.pctAccount, 1, "%")} />
              <Stat label="Avg" value={px(position.avgCost)} />
              <Stat label="Stop" value={px(position.stop)} />
              <Stat label="Risk" value={position.riskR == null ? "—" : `${num(position.riskR, 2)}R`} title={money(position.riskDollars)} />
            </dl>
          ) : null}
          <div className="context">
            <span>ADR <b>{num(props.daily.adr, 1, "%")}</b></span>
            <span>ATR <b>{px(props.daily.atr)}</b></span>
            <span>RVOL <b>{num(props.quote?.rvol, 2, "×")}</b></span>
            <span>Sprd <b>{props.quote ? px(props.quote.ask - props.quote.bid) : "—"}</b></span>
            <span>1R <b>{money(props.rDollars).replace(".00", "")}</b></span>
            <span>3D low <b>{px(props.daily.low3)}</b></span>
          </div>
          {props.locked ? <div className="lock-note">Entries locked today. {props.locked}. Exits and stops still work.</div> : null}
        </div>

        <div className="rail-tabs" role="tablist">
          {(["trade", "trail", "ticket", "news"] as RailTab[]).map((item) => (
            <button key={item} role="tab" aria-selected={tab === item} className={tab === item ? "on" : ""} onClick={() => setTab(item)}>
              {item}
              {item === "trade" && props.orders.length ? <span className="count">{props.orders.length}</span> : null}
              {item === "trail" && props.trail ? <span className="count on-dot" /> : null}
              {item === "news" && today ? <span className="count">{today}</span> : null}
            </button>
          ))}
        </div>

        <div className="rail-body">
          {tab === "trade" ? (
            <>
              <Group title="Entry">
                <Key entry action="buy_orh_1" label="ORH 1m" sub={props.openingRange.m1 ? px(props.openingRange.m1) : "not set"} keys="F8" kind="orh" />
                <Key entry action="buy_orh_5" label="ORH 5m" sub={props.openingRange.m5 ? px(props.openingRange.m5) : "not set"} keys="F9" kind="orh" />
                <label className="key basis" title="Where ORH entries put their stop">
                  <span className="key-meta">ORH stop</span>
                  <select value={props.orhStop} onChange={(event) => props.onOrhStop(event.target.value as "lod" | "mid" | "l3")}>
                    <option value="lod">Low of day</option>
                    <option value="mid">Half range</option>
                    <option value="l3">3-day low</option>
                  </select>
                </label>
                <Key entry action="buy_100_lod" label="1R · LOD" sub={px(stopLod)} keys="Ctrl+2" kind="buy" title={`Risk ${money(props.rDollars)}, stop under the low of day`} />
                <Key entry action="buy_100_mid" label="1R · ½ rng" sub={px(stopMid)} keys="Ctrl+Y" kind="buy" title={`Risk ${money(props.rDollars)}, stop at half the day's range`} />
                <Key entry action="buy_100_l3" label="1R · 3D" sub={px(stopL3)} keys="Alt+4" kind="buy" title={`Risk ${money(props.rDollars)}, stop under the 3-day low`} />
                <Key entry action="buy_50_lod" label="½R · LOD" keys="Ctrl+3" kind="buy" title={`Risk ${money(props.rDollars / 2)}, stop under the low of day`} />
                <Key entry action="buy_50_mid" label="½R · ½ rng" keys="F11" kind="buy" title={`Risk ${money(props.rDollars / 2)}, stop at half the day's range`} />
                <Key entry action="buy_50_l3" label="½R · 3D" keys="Alt+5" kind="buy" title={`Risk ${money(props.rDollars / 2)}, stop under the 3-day low`} />
              </Group>
              <Group
                title="Stop"
                aside={
                  <button className="link" disabled={flat || !position?.stopOrderId} onClick={() => props.onAction("arm_move")}>
                    Drag on chart
                  </button>
                }
              >
                <Key action="stop_lod" label="Low of day" sub={px(stopLod)} keys="Ctrl+7" kind="stop" disabled={flat} />
                <Key action="stop_mid" label="Half range" sub={px(stopMid)} keys="Ctrl+X" kind="stop" disabled={flat} title="Half the day's range, one cent under" />
                <Key action="stop_l3" label="3-day low" sub={px(stopL3)} keys="Alt+3" kind="stop" disabled={flat} title="Lowest low of the last three sessions, today included" />
              </Group>
              <Group title="Scale out">
                <Key action="trim_20" label="20%" kind="sell" disabled={flat} />
                <Key action="sell_33" label="33%" keys="Ctrl+5" kind="sell" disabled={flat} />
                <Key action="sell_50_last" label="50%" keys="Ctrl+6" kind="sell" disabled={flat} />
                <Key action="sell_70" label="70%+BE" keys="Ctrl+4" kind="sell" disabled={flat} title="Sell 70%, stop the rest at cost" />
                <Key action="sell_100" label="All" sub="bid" kind="sell" disabled={flat} />
                <Key action="arm_trim" label="At click" sub="33%" disabled={flat} />
              </Group>
              <div className="working">
                <div className="section-head">
                  <span className="label">Working</span>
                  {props.orders.length ? (
                    <button className="link" disabled={off} onClick={() => props.onAction("cancel")}>
                      Cancel all <kbd>Ctrl+C</kbd>
                    </button>
                  ) : null}
                </div>
                <FitList items={props.orders} rowHeight={28} empty={<p className="quiet">No working orders.</p>}>
                  {(visible) => (
                    <ul className="orders">
                      {visible.map((order) => (
                        <li key={order.id} className={order.active ? "" : "waiting"} title={order.active ? order.status : "Waits for its entry to fill"}>
                          <span className={`side ${order.side === "BUY" ? "up" : "down"}`}>{order.side}</span>
                          <span className="grow">
                            <span className="num">{order.qty}</span> {order.type} <span className="num">{px(orderPrice(order))}</span>
                            <span className="faint"> · {order.label || order.tif}</span>
                          </span>
                          <button className="x" onClick={() => props.onCancel(order.id)} disabled={off} aria-label="Cancel order">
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

          {tab === "trail" ? <TrailPanel trail={props.trail} daily={props.daily} disabled={off || flat} onTrail={props.onTrail} /> : null}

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
                <Key entry action="buy_10" label="$10" sub="$1 stop" keys="Ctrl+P" kind="buy" />
                <Key entry action="freeroll" label="Freeroll" keys="Ctrl+=" kind="buy" disabled={flat} />
                <Key entry action="test_open" label="Test open" keys="F10" />
                <Key action="sell_50" label="50%" sub="bid" kind="sell" disabled={flat} />
              </Group>
            </>
          ) : null}

          {tab === "news" ? (
            <div className="rail-news">
              <div className="section-head">
                <span className="label">{today ? `${today} in the last 24 hours` : "Latest"}</span>
                <button className="link" onClick={props.onNewsAll}>
                  All {props.news.length} →
                </button>
              </div>
              {props.newsStatus ? <p className="quiet">{props.newsStatus}</p> : null}
              <FitList
                items={props.news.slice().reverse()}
                rowHeight={46}
                resetKey={props.symbol}
                empty={<p className="quiet">No news for {props.symbol} from Massive yet.</p>}
              >
                {(visible) => (
                  <ul className="mini-news">
                    {visible.map((item) => (
                      <li key={item.id} onClick={() => props.onNewsGoto(item.time)} title="Show on the chart">
                        <i style={{ background: SENTIMENT_COLOR[item.sentiment ?? "none"] }} />
                        <span className="mini-title">{item.title}</span>
                        <span className="faint">{ago(item.time)}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </FitList>
            </div>
          ) : null}
        </div>
      </aside>
    </KeyContext.Provider>
  );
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

function Stat(props: { label: string; value: string; tone?: string; title?: string }) {
  return (
    <div className="stat" title={props.title}>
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
  const explain =
    mode === "chandelier"
      ? "Highest high of the last N days, minus k × ATR."
      : mode === "atr"
        ? "Last price minus k × ATR."
        : "A daily moving average, minus an optional ATR cushion.";
  return (
    <div className="trail">
      <div className="seg wide" role="tablist" aria-label="Trail type">
        {(["chandelier", "atr", "ma"] as TrailMode[]).map((item) => (
          <button key={item} className={mode === item ? "on" : ""} onClick={() => pick(item)}>
            {item === "chandelier" ? "Chandelier" : item === "atr" ? "ATR" : "Moving avg"}
          </button>
        ))}
      </div>
      <p className="quiet">{explain}</p>
      <div className="trail-row">
        {mode !== "atr" ? (
          <label className="field">
            <span>{mode === "ma" ? "Period" : "High of (days)"}</span>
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
            <span className="num field-value">{px(props.daily.atr)}</span>
          </div>
        )}
      </div>
      <div className="trail-status">
        {props.trail ? (
          <span>
            {trailName(props.trail)} · level <b>{px(level)}</b>
            {level == null ? " · waiting on daily bars" : ""}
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
