import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Splitter } from "./Splitter";
import type { Account, DeskState, Fill, Position, Quote, WorkingOrder } from "./types";
import { compact, money, num, orderPrice, pct, px, signed, tone } from "./format";

export type DockTab = "news" | "positions" | "orders" | "fills" | "tape" | "log";
type SortKey = "symbol" | "last" | "changePct" | "adr" | "rvol" | "fromHigh";

const NEW_LIST = "__new__";
const HOLD_MS = 700;
const COLUMNS: { key: SortKey; label: string; title?: string }[] = [
  { key: "symbol", label: "Symbol" },
  { key: "last", label: "Last" },
  { key: "changePct", label: "Chg" },
  { key: "adr", label: "ADR", title: "Average daily range, 20 sessions" },
  { key: "rvol", label: "RVOL", title: "Volume today vs 20-day average" },
  { key: "fromHigh", label: "Off high", title: "Distance from the 52-week high" },
];

type Props = {
  state: DeskState;
  quotes: Map<string, Quote>;
  onSymbol: (symbol: string) => void;
  onWatch: (op: string, name: string, symbol?: string) => void;
  onFlatten: () => void;
  onPanic: () => void;
  ready: boolean;
  tab: DockTab;
  setTab: (tab: DockTab) => void;
  news: ReactNode;
  newsCount: number;
  log: ReactNode;
  onListsDrag: (delta: number) => void;
  onListsReset: () => void;
};

export function BottomDock(props: Props) {
  const { tab, setTab } = props;
  const [listName, setListName] = useState("Main");
  const [symbol, setSymbol] = useState("");
  const [sort, setSort] = useState<{ key: SortKey; dir: 1 | -1 }>({ key: "symbol", dir: 1 });
  const lists = Object.keys(props.state.lists).filter((name) => name !== "Markets");
  const shownList = lists.includes(listName) ? listName : lists[0] ?? "Main";
  const markets = props.state.lists.Markets ?? [];

  const rows = useMemo(() => {
    const items = (props.state.lists[shownList] ?? []).map((item) => ({ symbol: item, quote: props.quotes.get(item) }));
    const value = (row: (typeof items)[number]) => (sort.key === "symbol" ? row.symbol : row.quote?.[sort.key] ?? null);
    return items.sort((a, b) => {
      const left = value(a);
      const right = value(b);
      if (left == null) return 1;
      if (right == null) return -1;
      return (left < right ? -1 : left > right ? 1 : 0) * sort.dir;
    });
  }, [props.state.lists, shownList, props.quotes, sort]);

  const counts: Record<DockTab, number> = {
    news: props.newsCount,
    positions: props.state.positions.length,
    orders: props.state.orders.length,
    fills: props.state.fills.length,
    tape: 0,
    log: 0,
  };

  return (
    <div className="bottom">
      <section className="lists">
        <div className="list-head">
          <select
            aria-label="Watchlist"
            value={shownList}
            onChange={(event) => {
              if (event.target.value !== NEW_LIST) {
                setListName(event.target.value);
                return;
              }
              const name = window.prompt("Name the new list")?.trim();
              if (!name) return;
              props.onWatch("add-list", name);
              setListName(name);
            }}
          >
            {lists.map((name) => (
              <option key={name}>{name}</option>
            ))}
            <option value={NEW_LIST}>New list…</option>
          </select>
          <form
            style={{ display: "flex", flex: 1 }}
            onSubmit={(event) => {
              event.preventDefault();
              if (!symbol.trim()) return;
              props.onWatch("add", shownList, symbol.trim().toUpperCase());
              setSymbol("");
            }}
          >
            <input aria-label="Add symbol" placeholder="+ Add symbol" value={symbol} onChange={(event) => setSymbol(event.target.value)} />
          </form>
        </div>
        <div className="markets">
          {markets.map((item) => {
            const quote = props.quotes.get(item);
            return (
              <button key={item} className="market" onClick={() => props.onSymbol(item)}>
                <b>{item}</b>
                <span className="num">{quote ? px(quote.last) : "—"}</span>
                <span className={`num ${tone(quote?.changePct)}`}>{quote ? pct(quote.changePct) : ""}</span>
              </button>
            );
          })}
        </div>
        <table>
          <thead>
            <tr>
              {COLUMNS.map((column) => [
                column.key === "last" ? <th key="spark" aria-label="30 days" title="Last 30 daily closes" /> : null,
                <th
                  key={column.key}
                  title={column.title}
                  className={`sortable ${sort.key === column.key ? "sorted" : ""}`}
                  onClick={() => setSort((current) => ({ key: column.key, dir: current.key === column.key ? (current.dir === 1 ? -1 : 1) : column.key === "symbol" ? 1 : -1 }))}
                >
                  {column.label}
                  {sort.key === column.key ? (sort.dir === 1 ? " ↑" : " ↓") : ""}
                </th>,
              ])}
              <th aria-label="Remove" />
            </tr>
          </thead>
          <tbody>
            {rows.map(({ symbol: item, quote }) => (
              <tr key={item} className={item === props.state.symbol ? "active" : ""} onClick={() => props.onSymbol(item)}>
                <td>{item}</td>
                <td className="spark-cell">
                  <Spark values={props.state.sparks?.[item]} />
                </td>
                <td>{quote ? px(quote.last) : "—"}</td>
                <td className={tone(quote?.changePct)}>{quote ? pct(quote.changePct) : "—"}</td>
                <td>{num(quote?.adr, 1, "%")}</td>
                <td className={quote?.rvol != null && quote.rvol >= 1.5 ? "hot" : ""}>{num(quote?.rvol, 2, "×")}</td>
                <td className={quote?.fromHigh != null && quote.fromHigh > -5 ? "hot" : ""}>{num(quote?.fromHigh, 1, "%")}</td>
                <td>
                  <button
                    className="remove"
                    aria-label={`Remove ${item} from ${shownList}`}
                    title="Remove"
                    onClick={(event) => {
                      event.stopPropagation();
                      props.onWatch("remove", shownList, item);
                    }}
                  >
                    ✕
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {rows.length === 0 ? <p className="empty">Empty list. Add a symbol above.</p> : null}
      </section>

      <Splitter dir="x" label="Resize watchlist" onDrag={props.onListsDrag} onReset={props.onListsReset} />

      <section className="table-wrap">
        <div className="tabs" role="tablist">
          {(["news", "positions", "orders", "fills", "tape", "log"] as DockTab[]).map((item) => (
            <button key={item} role="tab" aria-selected={tab === item} className={tab === item ? "on" : ""} onClick={() => setTab(item)}>
              {item}
              {counts[item] ? <span className="count">{counts[item]}</span> : null}
            </button>
          ))}
        </div>
        {tab === "news" ? props.news : null}
        {tab === "log" ? props.log : null}
        {tab === "positions" ? <Positions rows={props.state.positions} active={props.state.symbol} onSymbol={props.onSymbol} /> : null}
        {tab === "orders" ? <Orders rows={props.state.orders} onSymbol={props.onSymbol} /> : null}
        {tab === "fills" ? <Fills rows={props.state.fills} /> : null}
        {tab === "tape" ? <Tape state={props.state} /> : null}
      </section>

      <AccountPanel account={props.state.account} ready={props.ready} onFlatten={props.onFlatten} onPanic={props.onPanic} />
    </div>
  );
}

function Positions(props: { rows: Position[]; active: string; onSymbol: (symbol: string) => void }) {
  if (props.rows.length === 0) return <p className="empty">No open positions.</p>;
  return (
    <table>
      <thead>
        <tr>
          <th>Symbol</th>
          <th>Qty</th>
          <th>Avg</th>
          <th>Last</th>
          <th>Open</th>
          <th>Open R</th>
          <th>Acct</th>
          <th>Stop</th>
          <th>Risk</th>
          <th>Trend</th>
        </tr>
      </thead>
      <tbody>
        {props.rows.map((row) => (
          <tr key={row.symbol} className={row.symbol === props.active ? "active" : ""} onClick={() => props.onSymbol(row.symbol)}>
            <td>{row.symbol}</td>
            <td>{row.qty.toLocaleString("en-US")}</td>
            <td>{px(row.avgCost)}</td>
            <td>{px(row.last)}</td>
            <td className={tone(row.openPnl)}>{money(row.openPnl)}</td>
            <td className={tone(row.openR)}>{signed(row.openR)}R</td>
            <td>{num(row.pctAccount, 1, "%")}</td>
            <td className={row.stop == null ? "down" : ""}>{row.stop == null ? "none" : px(row.stop)}</td>
            <td>{row.riskR == null ? "—" : `${num(row.riskR, 2)}R`}</td>
            <td className={row.belowEma20 ? "down" : row.belowEma10 ? "flat" : "up"}>
              {row.belowEma20 ? "< 20 EMA" : row.belowEma10 ? "< 10 EMA" : row.belowEma10 == null ? "—" : "above"}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Orders(props: { rows: WorkingOrder[]; onSymbol: (symbol: string) => void }) {
  if (props.rows.length === 0) return <p className="empty">No working orders.</p>;
  return (
    <table>
      <thead>
        <tr>
          <th>Symbol</th>
          <th>Side</th>
          <th>Qty</th>
          <th>Type</th>
          <th>Price</th>
          <th>TIF</th>
          <th>Status</th>
        </tr>
      </thead>
      <tbody>
        {props.rows.map((row) => (
          <tr key={row.id} onClick={() => props.onSymbol(row.symbol)}>
            <td>{row.symbol}</td>
            <td className={row.side === "BUY" ? "up" : "down"}>{row.side}</td>
            <td>{row.qty}</td>
            <td>{row.type}</td>
            <td>{px(orderPrice(row))}</td>
            <td>{row.tif}</td>
            <td className="flat">{row.active ? row.status : "waits for entry"}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Fills(props: { rows: Fill[] }) {
  if (props.rows.length === 0) return <p className="empty">No fills yet.</p>;
  return (
    <table>
      <thead>
        <tr>
          <th>Time</th>
          <th>Symbol</th>
          <th>Side</th>
          <th>Qty</th>
          <th>Price</th>
        </tr>
      </thead>
      <tbody>
        {props.rows.map((row, index) => (
          <tr key={`${row.time}-${row.symbol}-${index}`}>
            <td className="mono">{row.time}</td>
            <td>{row.symbol}</td>
            <td className={row.side === "BUY" ? "up" : "down"}>{row.side}</td>
            <td>{row.qty}</td>
            <td>{px(row.price)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Tape(props: { state: DeskState }) {
  const { bids, asks } = props.state.depth;
  const biggest = Math.max(1, ...bids.map((level) => level.size), ...asks.map((level) => level.size));
  const error = props.state.depthError || props.state.tapeError;
  return (
    <div className="tape">
      <div>
        <h2>Depth</h2>
        {error ? <p className="quiet">{error}</p> : null}
        <ul>
          {asks.slice().reverse().map((level) => (
            <li key={`a${level.price}`} className="down">
              <span className="bar" style={{ width: `${(level.size / biggest) * 100}%`, background: "var(--down)" }} />
              <span>{px(level.price)}</span>
              <span>{compact(level.size)}</span>
            </li>
          ))}
          {bids.map((level) => (
            <li key={`b${level.price}`} className="up">
              <span className="bar" style={{ width: `${(level.size / biggest) * 100}%`, background: "var(--up)" }} />
              <span>{px(level.price)}</span>
              <span>{compact(level.size)}</span>
            </li>
          ))}
        </ul>
      </div>
      <div>
        <h2>Time & sales</h2>
        <ul>
          {props.state.tape.map((print, index) => (
            <li key={`${print.time}-${index}`} className={print.side === "buy" ? "up" : print.side === "sell" ? "down" : "flat"}>
              <span>{print.time}</span>
              <span>{px(print.price)}</span>
              <span>{compact(print.size)}</span>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}

function AccountPanel(props: { account: Account; ready: boolean; onFlatten: () => void; onPanic: () => void }) {
  // On touch screens panic needs a deliberate hold. A tap or a scroll never fires it.
  const [holding, setHolding] = useState(false);
  const [armed, setArmed] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  const coarse = () => window.matchMedia("(pointer: coarse)").matches;

  function reset() {
    window.clearTimeout(timer.current);
    setHolding(false);
    setArmed(false);
  }

  useEffect(() => () => window.clearTimeout(timer.current), []);

  const a = props.account;
  return (
    <section className="account">
      <div className="section-head" style={{ margin: 0 }}>
        <h2>Account</h2>
        <span className={`num ${tone(a.dayPnl)}`}>{signed(a.dayR)}R today</span>
      </div>
      <dl>
        <Row label="Net liquidation" value={money(a.netLiq)} />
        <Row label="Day P&L" value={money(a.dayPnl)} tone={tone(a.dayPnl)} />
        <Row label="Unrealized" value={money(a.unrealized)} tone={tone(a.unrealized)} />
        <Row label="Realized" value={money(a.realized)} tone={tone(a.realized)} />
        <Row label="Cash" value={money(a.cash)} />
        <Row label="Buying power" value={money(a.buyingPower)} />
      </dl>
      <div className="exit">
        <button className="btn sell wide" style={{ justifyContent: "center" }} disabled={!props.ready} onClick={props.onFlatten}>
          Flatten symbol <kbd>Ctrl+9</kbd>
        </button>
        <button
          className={`btn panic wide ${holding ? "holding" : ""}`}
          disabled={!props.ready}
          onClick={() => {
            if (!coarse()) props.onPanic();
          }}
          onPointerDown={() => {
            if (!coarse()) return;
            setHolding(true);
            timer.current = window.setTimeout(() => setArmed(true), HOLD_MS);
          }}
          onPointerUp={() => {
            if (armed) props.onPanic();
            reset();
          }}
          onPointerLeave={reset}
          onPointerCancel={reset}
          onContextMenu={(event) => event.preventDefault()}
        >
          <span className="fill" />
          <span>{armed ? "Release to close all" : holding ? "Keep holding…" : "Close everything"}</span>
          <kbd>Ctrl+Q</kbd>
        </button>
      </div>
    </section>
  );
}

function Row(props: { label: string; value: string; tone?: string }) {
  return (
    <div>
      <dt>{props.label}</dt>
      <dd className={props.tone}>{props.value}</dd>
    </div>
  );
}

function Spark(props: { values: number[] | undefined }) {
  const values = props.values;
  if (!values || values.length < 2) return <span className="faint">—</span>;
  const low = Math.min(...values);
  const high = Math.max(...values);
  const span = high - low || 1;
  const width = 64;
  const height = 18;
  const points = values
    .map((value, index) => `${((index / (values.length - 1)) * width).toFixed(1)},${(height - 2 - ((value - low) / span) * (height - 4)).toFixed(1)}`)
    .join(" ");
  const up = values[values.length - 1] >= values[0];
  return (
    <svg className="spark" width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true">
      <polyline points={points} fill="none" stroke={up ? "var(--up)" : "var(--down)"} strokeWidth="1.3" strokeLinejoin="round" />
    </svg>
  );
}
