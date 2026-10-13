import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { FitList } from "./fit";
import { Splitter } from "./Splitter";
import type { Account, DeskState, Fill, PastOrder, Position, Quote, WorkingOrder } from "./types";
import { compact, money, num, orderPrice, pct, px, signed, tone } from "./format";

export type DockTab = "news" | "positions" | "orders" | "fills" | "tape" | "log";
type SortKey = "symbol" | "last" | "changePct" | "adr" | "rvol" | "fromHigh";

const NEW_LIST = "__new__";
const HOLD_MS = 700;
const ROW = 24;
const HEAD = 24;
const COLUMNS: { key: SortKey; label: string; title?: string }[] = [
  { key: "symbol", label: "Symbol" },
  { key: "last", label: "Last" },
  { key: "changePct", label: "Chg" },
  { key: "adr", label: "ADR", title: "Average daily range, 20 sessions" },
  { key: "rvol", label: "RVOL", title: "Volume today vs 20-day average" },
  { key: "fromHigh", label: "Off hi", title: "Distance from the 52-week high" },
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
  onAccountDrag: (delta: number) => void;
  onAccountReset: () => void;
  onCancel: (id: string) => void;
  onCancelAll: () => void;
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

  const openBySymbol = useMemo(() => {
    const map = new Map<string, number>();
    for (const order of props.state.orders) map.set(order.symbol, (map.get(order.symbol) ?? 0) + 1);
    return map;
  }, [props.state.orders]);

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
            style={{ display: "flex", flex: 1, minWidth: 0 }}
            onSubmit={(event) => {
              event.preventDefault();
              if (!symbol.trim()) return;
              props.onWatch("add", shownList, symbol.trim().toUpperCase());
              setSymbol("");
            }}
          >
            <input aria-label="Add symbol" placeholder="+ Add" value={symbol} onChange={(event) => setSymbol(event.target.value)} />
          </form>
        </div>
        <div className="markets">
          {markets.map((item) => {
            const quote = props.quotes.get(item);
            return (
              <button key={item} className="market" onClick={() => props.onSymbol(item)} title={`${item} ${quote ? px(quote.last) : ""}`}>
                <b>{item}</b>
                <span className={`num ${tone(quote?.changePct)}`}>{quote ? pct(quote.changePct) : "—"}</span>
              </button>
            );
          })}
        </div>
        <FitList
          items={rows}
          rowHeight={ROW}
          reserve={HEAD}
          resetKey={shownList}
          empty={<p className="empty">Empty list. Add a symbol above.</p>}
        >
          {(visible) => (
            <table>
              <thead>
                <tr>
                  {COLUMNS.map((column) => [
                    column.key === "last" ? <th key="spark" aria-label="30 days" title="Last 30 daily closes" /> : null,
                    <th
                      key={column.key}
                      title={column.title}
                      className={`sortable ${sort.key === column.key ? "sorted" : ""}`}
                      onClick={() =>
                        setSort((current) => ({
                          key: column.key,
                          dir: current.key === column.key ? (current.dir === 1 ? -1 : 1) : column.key === "symbol" ? 1 : -1,
                        }))
                      }
                    >
                      {column.label}
                      {sort.key === column.key ? (sort.dir === 1 ? " ↑" : " ↓") : ""}
                    </th>,
                  ])}
                  <th aria-label="Remove" />
                </tr>
              </thead>
              <tbody>
                {visible.map(({ symbol: item, quote }) => (
                  <tr key={item} className={item === props.state.symbol ? "active" : ""} onClick={() => props.onSymbol(item)}>
                    <td>
                      {item}
                      <OpenMark count={openBySymbol.get(item)} />
                    </td>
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
          )}
        </FitList>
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
        <div className="tab-body">
          {tab === "news" ? props.news : null}
          {tab === "log" ? props.log : null}
          {tab === "positions" ? (
            <Positions rows={props.state.positions} active={props.state.symbol} open={openBySymbol} onSymbol={props.onSymbol} />
          ) : null}
          {tab === "orders" ? (
            <Orders
              rows={props.state.orders}
              history={props.state.history ?? []}
              ready={props.ready}
              onSymbol={props.onSymbol}
              onCancel={props.onCancel}
              onCancelAll={props.onCancelAll}
            />
          ) : null}
          {tab === "fills" ? <Fills rows={props.state.fills} /> : null}
          {tab === "tape" ? <Tape state={props.state} /> : null}
        </div>
      </section>

      <Splitter dir="x" label="Resize account" onDrag={props.onAccountDrag} onReset={props.onAccountReset} />

      <AccountPanel account={props.state.account} ready={props.ready} onFlatten={props.onFlatten} onPanic={props.onPanic} />
    </div>
  );
}

function OpenMark(props: { count: number | undefined }) {
  if (!props.count) return null;
  return (
    <span className="open-mark" title={`${props.count} open ${props.count === 1 ? "order" : "orders"}`}>
      {props.count}
    </span>
  );
}

function Positions(props: { rows: Position[]; active: string; open: Map<string, number>; onSymbol: (symbol: string) => void }) {
  return (
    <FitList items={props.rows} rowHeight={ROW} reserve={HEAD} empty={<p className="empty">No open positions.</p>}>
      {(visible) => (
        <table>
          <thead>
            <tr>
              <th>Symbol</th>
              <th>Qty</th>
              <th>Avg</th>
              <th>Last</th>
              <th>Open</th>
              <th>R</th>
              <th title="Share of the account">Acct</th>
              <th>Stop</th>
              <th title="Risk to the stop, in R">Risk</th>
              <th>Trend</th>
            </tr>
          </thead>
          <tbody>
            {visible.map((row) => (
              <tr key={row.symbol} className={row.symbol === props.active ? "active" : ""} onClick={() => props.onSymbol(row.symbol)}>
                <td>
                  {row.symbol}
                  <OpenMark count={props.open.get(row.symbol)} />
                </td>
                <td>{row.qty.toLocaleString("en-US")}</td>
                <td>{px(row.avgCost)}</td>
                <td>{px(row.last)}</td>
                <td className={tone(row.openPnl)} title={pct(row.openPnlPct)}>
                  {money(row.openPnl)}
                </td>
                <td className={tone(row.openR)}>{signed(row.openR)}</td>
                <td>{num(row.pctAccount, 0, "%")}</td>
                <td className={row.stop == null ? "down" : ""}>{row.stop == null ? "none" : px(row.stop)}</td>
                <td>{row.riskR == null ? "—" : num(row.riskR, 2)}</td>
                <td className={row.belowEma20 ? "down" : row.belowEma10 ? "flat" : "up"}>
                  {row.belowEma20 ? "< 20E" : row.belowEma10 ? "< 10E" : row.belowEma10 == null ? "—" : "above"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </FitList>
  );
}

function Orders(props: {
  rows: WorkingOrder[];
  history: PastOrder[];
  ready: boolean;
  onSymbol: (symbol: string) => void;
  onCancel: (id: string) => void;
  onCancelAll: () => void;
}) {
  const [view, setView] = useState<"open" | "today">("open");
  const open = view === "open";
  const items: (WorkingOrder | PastOrder)[] = open ? props.rows : props.history;
  return (
    <div className="orders-panel">
      <div className="panel-bar">
        <div className="seg">
          <button className={open ? "on" : ""} onClick={() => setView("open")}>
            Open <span className="faint">{props.rows.length}</span>
          </button>
          <button className={!open ? "on" : ""} onClick={() => setView("today")}>
            Done today <span className="faint">{props.history.length}</span>
          </button>
        </div>
        <span className="spacer" />
        {open && props.rows.length ? (
          <button className="btn sell slim" disabled={!props.ready} onClick={props.onCancelAll} title="Cancel every open order. Positions stay as they are.">
            Cancel all {props.rows.length}
          </button>
        ) : null}
      </div>
      <FitList
        items={items}
        rowHeight={ROW}
        reserve={HEAD}
        resetKey={view}
        empty={<p className="empty">{open ? "No open orders." : "No finished orders yet today."}</p>}
      >
        {(visible) => (
          <table>
            <thead>
              <tr>
                <th>Status</th>
                <th>Symbol</th>
                <th>Side</th>
                <th>Qty</th>
                <th>Type</th>
                <th>Price</th>
                <th>TIF</th>
                <th>{open ? "Label" : "Time"}</th>
                <th aria-label="Actions" />
              </tr>
            </thead>
            <tbody>
              {visible.map((row) => {
                const done = "time" in row;
                const status = done ? row.status : row.active ? (row.status === "PendingCancel" ? "Cancelling" : "Open") : "Waits";
                return (
                  <tr key={`${row.id}-${done ? row.time : ""}`} className={done ? "done" : ""} onClick={() => props.onSymbol(row.symbol)}>
                    <td>
                      <span className={`state ${status.toLowerCase()}`} title={done ? row.status : row.active ? row.status : "Waits for its entry to fill"}>
                        {status}
                      </span>
                    </td>
                    <td>{row.symbol}</td>
                    <td className={row.side === "BUY" ? "up" : "down"}>{row.side}</td>
                    <td>{done && row.filled && row.filled !== row.qty ? `${row.filled}/${row.qty}` : row.qty}</td>
                    <td>{row.type}</td>
                    <td>{done && row.fillPrice ? px(row.fillPrice) : px(orderPrice(row))}</td>
                    <td>{row.tif}</td>
                    <td className="flat">{done ? row.time : row.label}</td>
                    <td>
                      {!done ? (
                        <button
                          className="cancel-x"
                          disabled={!props.ready}
                          title="Cancel this order"
                          aria-label={`Cancel ${row.side} ${row.qty} ${row.symbol}`}
                          onClick={(event) => {
                            event.stopPropagation();
                            props.onCancel(row.id);
                          }}
                        >
                          Cancel
                        </button>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </FitList>
    </div>
  );
}

function Fills(props: { rows: Fill[] }) {
  return (
    <FitList items={props.rows} rowHeight={ROW} reserve={HEAD} empty={<p className="empty">No fills yet.</p>}>
      {(visible) => (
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
            {visible.map((row, index) => (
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
      )}
    </FitList>
  );
}

function Tape(props: { state: DeskState }) {
  const { bids, asks } = props.state.depth;
  const biggest = Math.max(1, ...bids.map((level) => level.size), ...asks.map((level) => level.size));
  const error = props.state.depthError || props.state.tapeError;
  const depth = [
    ...asks.slice(0, 6).reverse().map((level) => ({ ...level, side: "ask" as const })),
    ...bids.slice(0, 6).map((level) => ({ ...level, side: "bid" as const })),
  ];
  return (
    <div className="tape">
      <div className="tape-col">
        <h2>Depth{error ? <span className="faint"> · {error}</span> : null}</h2>
        <ul>
          {depth.map((level) => (
            <li key={`${level.side}${level.price}`} className={level.side === "ask" ? "down" : "up"}>
              <span className="bar" style={{ width: `${(level.size / biggest) * 100}%`, background: level.side === "ask" ? "var(--down)" : "var(--up)" }} />
              <span>{px(level.price)}</span>
              <span>{compact(level.size)}</span>
            </li>
          ))}
        </ul>
      </div>
      <div className="tape-col">
        <h2>Time & sales</h2>
        <FitList items={props.state.tape} rowHeight={18}>
          {(visible) => (
            <ul>
              {visible.map((print, index) => (
                <li key={`${print.time}-${index}`} className={print.side === "buy" ? "up" : print.side === "sell" ? "down" : "flat"}>
                  <span>{print.time}</span>
                  <span>{px(print.price)}</span>
                  <span>{compact(print.size)}</span>
                </li>
              ))}
            </ul>
          )}
        </FitList>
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
      <div className="account-head">
        <h2>Account</h2>
        <span className={`num ${tone(a.dayPnl)}`}>
          {money(a.dayPnl)} · {signed(a.dayR)}R
        </span>
      </div>
      <dl className="account-grid">
        <Row label="Net liq" value={money(a.netLiq)} />
        <Row label="Cash" value={money(a.cash)} />
        <Row label="Unreal" value={money(a.unrealized)} tone={tone(a.unrealized)} />
        <Row label="Realized" value={money(a.realized)} tone={tone(a.realized)} />
        <Row label="Buying pwr" value={money(a.buyingPower)} />
        <Row label="1R risk" value={money(a.rDollars)} />
      </dl>
      <div className="exit">
        <button className="btn sell" disabled={!props.ready} onClick={props.onFlatten} title="Flatten this symbol">
          Flatten <kbd>Ctrl+9</kbd>
        </button>
        <button
          className={`btn panic ${holding ? "holding" : ""}`}
          disabled={!props.ready}
          title="Close every position"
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
          <span>{armed ? "Release" : holding ? "Hold…" : "Close all"}</span>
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
  const width = 56;
  const height = 16;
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
