import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { FitList, ScrollList } from "./fit";
import { useSort } from "./sort";
import { Shield, stopPctLabel } from "./TradePanel";
import type { Account, DeskState, Fill, PastOrder, Position, WorkingOrder } from "./types";
import { compact, money, moneyIn, num, orderPrice, pct, px, signed, tone } from "./format";

export type DockTab = "positions" | "orders" | "fills" | "alerts" | "tape" | "news" | "log" | "account";

const HOLD_MS = 700;

type Props = {
  state: DeskState;
  onSymbol: (symbol: string) => void;
  onFlatten: () => void;
  onPanic: () => void;
  ready: boolean;
  tab: DockTab;
  setTab: (tab: DockTab) => void;
  news: ReactNode;
  newsCount: number;
  log: ReactNode;
  alerts: ReactNode;
  alertCount: number;
  keys: Record<string, string>;
  onCancel: (id: string) => void;
  onCancelAll: () => void;
};

const TABS: [DockTab, string][] = [
  ["positions", "Positions"],
  ["orders", "Orders"],
  ["fills", "Fills"],
  ["alerts", "Alerts"],
  ["tape", "Tape"],
  ["news", "News"],
  ["log", "Log"],
  ["account", "Account"],
];

/** Under the charts: everything the account holds, with the exits always in reach. */
export function BookPanel(props: Props) {
  const { tab, setTab } = props;
  const openBySymbol = useMemo(() => {
    const map = new Map<string, number>();
    for (const order of props.state.orders) map.set(order.symbol, (map.get(order.symbol) ?? 0) + 1);
    return map;
  }, [props.state.orders]);

  const counts: Partial<Record<DockTab, number>> = {
    news: props.newsCount,
    positions: props.state.positions.length,
    orders: props.state.orders.length,
    fills: props.state.fills.length,
    alerts: props.alertCount,
  };
  const positions = props.state.positions;
  // Core holdings have no stop by design; only trades without one are a problem.
  const trades = positions.filter((row) => !row.core);
  const naked = trades.filter((row) => row.stop == null || (row.uncovered ?? 0) > 0);
  const book = props.state.portfolio;
  // IB's account figure is in dollars; adding the rows would mix pounds and euros into it.
  const unrealized = props.state.account.unrealized;

  return (
    <section className="book" aria-label="Account activity">
      <div className="book-bar">
        <div className="book-tabs" role="tablist" aria-label="Account activity">
          {TABS.map(([item, label]) => (
            <button key={item} role="tab" aria-selected={tab === item} className={tab === item ? "on" : ""} onClick={() => setTab(item)}>
              {label}
              {counts[item] ? <span className="count">{counts[item]}</span> : null}
            </button>
          ))}
        </div>
        {positions.length ? (
          <span className="book-summary">
            {book && book.trades ? (
              <span
                title={[
                  `Risk to your working stops across ${book.trades} ${book.trades === 1 ? "trade" : "trades"}, core holdings left out. An estimate: a gap through a stop loses more.`,
                  book.unprotected.length ? `Shares with no stop: ${naked.map((row) => `${row.symbol} ${row.uncovered ?? Math.abs(row.qty)}`).join(", ")} (not in the risk figure).` : "",
                  book.sectors.length ? `Exposure by sector: ${book.sectors.map((item) => `${item.name} ${item.pct}%`).join(", ")}.` : "",
                  book.core ? `Core: ${book.core} ${book.core === 1 ? "holding" : "holdings"}, ${book.coreExposurePct}% of the account.` : "",
                ]
                  .filter(Boolean)
                  .join("\n")}
              >
                Trade risk <b className="num">{money(book.riskDollars)}</b>
                <span className="faint num"> {num(book.riskR, 2, "R")} · {num(book.riskPct, 2, "%")}</span>
                {book.unprotected.length ? <span className="down"> +{book.unprotected.length} no stop</span> : null}
                <span className="faint"> · Exposure </span>
                <b className="num">{num(book.exposurePct, 0, "%")}</b>
              </span>
            ) : null}
            <span>
              Unrealized <b className={`num ${tone(unrealized)}`}>{money(unrealized)}</b>
            </span>
          </span>
        ) : null}
      </div>
      <div className="tab-body">
        {tab === "news" ? props.news : null}
        {tab === "log" ? props.log : null}
        {tab === "alerts" ? props.alerts : null}
        {tab === "positions" ? <Positions rows={positions} active={props.state.symbol} open={openBySymbol} onSymbol={props.onSymbol} /> : null}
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
        {tab === "account" ? <AccountPanel account={props.state.account} /> : null}
      </div>
      <div className="book-foot">
        {positions.length === 0 ? (
          <span className="faint">No open positions</span>
        ) : naked.length ? (
          <span className="unprotected">
            {naked.length > 1
              ? `${naked.length} positions have shares with no protective stop`
              : naked[0].stop == null
                ? `${naked[0].symbol} has no protective stop`
                : `${naked[0].symbol}: ${naked[0].uncovered} of ${naked[0].qty} shares have no protective stop`}
          </span>
        ) : trades.length === 0 ? (
          <span className="faint">Core holdings only · no trades open</span>
        ) : (
          <span className="protected">
            <Shield /> {trades.length === 1 ? "The trade has" : `All ${trades.length} trades have`} a protective stop
            {trades.length < positions.length ? <span className="faint"> · {positions.length - trades.length} core</span> : null}
          </span>
        )}
        <span className="spacer" />
        <Exits
          symbol={props.state.symbol}
          held={positions.some((row) => row.symbol === props.state.symbol)}
          any={positions.length > 0}
          ready={props.ready}
          keys={props.keys}
          onFlatten={props.onFlatten}
          onPanic={props.onPanic}
        />
      </div>
    </section>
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

const trendRank = (row: Position) => (row.belowEma10 == null ? null : row.belowEma20 ? 2 : row.belowEma10 ? 1 : 0);

function Positions(props: { rows: Position[]; active: string; open: Map<string, number>; onSymbol: (symbol: string) => void }) {
  const { sorted, th } = useSort(
    "desk.sort.positions",
    {
      symbol: (row: Position) => row.symbol,
      bought: (row) => row.openedDay,
      day: (row) => row.daysHeld,
      qty: (row) => row.qty,
      avg: (row) => row.avgCost,
      last: (row) => row.last,
      open: (row) => row.openPnl,
      dayPnl: (row) => row.dayPnl,
      r: (row) => row.openR,
      realized: (row) => row.realizedPnl,
      unrealized: (row) => row.unrealizedPnl,
      acct: (row) => row.pctAccount,
      size: (row) => row.pctAccount,
      stop: (row) => row.stop,
      stopPct: (row) => row.stopPct,
      openRisk: (row) => row.openRisk,
      risk: (row) => row.riskR,
      trend: trendRank,
    },
    props.rows,
  );
  return (
    <ScrollList items={sorted} empty={<p className="empty">No open positions.</p>}>
      {(visible) => (
        <table>
          <thead>
            <tr>
              {th("symbol", "Symbol")}
              {th("bought", "Bought", "Date the position was opened (New York). From the desk's own fills; a position bought elsewhere shows the day the desk first saw it")}
              {th("day", "Day", "Sessions in the trade; the entry day is day 1")}
              {th("qty", "Qty")}
              {th("avg", "Avg")}
              {th("last", "Last")}
              {th("open", "Open")}
              {th("dayPnl", "Day P&L", "Today's P&L on the holding. Held overnight: from yesterday's close. Bought today: from the fill. Live figures come from IB")}
              {th("r", "R")}
              {th("realized", "Realized", "Realized today on this symbol: partial sells, net of commission. From IB in live")}
              {th("unrealized", "Unrealized", "Open P&L on the shares still held. From IB in live")}
              {th("acct", "Acct", "Share of the account")}
              {th("size", "Size", "Position value: shares × last. 100 shares at $1 is $100. In the holding's own currency")}
              {th("stop", "Stop")}
              {th("stopPct", "Stop %", "Stop distance from your average cost. $100 cost with a $99 stop is 1%. + = stop over cost")}
              {th("openRisk", "Open risk", "What you lose against your average cost if the stop fills at its price: (avg − stop) × shares. Moves with the stop. + = profit the stop locks in")}
              {th("risk", "Risk", "From the last price down to the stop, in R. Includes open profit you would give back")}
              {th("trend", "Trend", "Above both EMAs, under the 10 EMA, then under the 20 EMA")}
            </tr>
          </thead>
          <tbody>
            {visible.map((row) => (
              <tr key={row.symbol} className={`${row.symbol === props.active ? "active" : ""} ${row.core ? "core" : ""}`} onClick={() => props.onSymbol(row.symbol)}>
                <td>
                  {row.symbol}
                  {row.core ? (
                    <span className="core-tag" title="Long-term holding: no stop warnings, left out of trade risk. Change it in Trade → Manage.">
                      core
                    </span>
                  ) : null}
                  {row.currency && row.currency !== "USD" ? (
                    <span className="ccy" title={`Trades in ${row.currency}. Its prices and P&L are in ${row.currency}, not dollars.`}>
                      {row.currency}
                    </span>
                  ) : null}
                  <OpenMark count={props.open.get(row.symbol)} />
                </td>
                <td title={row.openedDay ?? undefined}>{boughtLabel(row.openedDay)}</td>
                <td title={row.openedDay ? `Opened ${row.openedDay}` : undefined}>{row.daysHeld ?? "—"}</td>
                <td>{row.qty.toLocaleString("en-US")}</td>
                <td>{px(row.avgCost)}</td>
                <td>{px(row.last)}</td>
                <td className={tone(row.openPnl)} title={pct(row.openPnlPct)}>
                  {moneyIn(row.openPnl, row.currency)}
                </td>
                <td className={row.dayPnl == null ? "" : tone(row.dayPnl)} title={row.dayR == null ? undefined : `${signed(row.dayR)}R`}>
                  {moneyIn(row.dayPnl, row.currency)}
                </td>
                <td className={tone(row.openR)}>{signed(row.openR)}</td>
                <td className={row.realizedPnl ? tone(row.realizedPnl) : "faint"}>{row.realizedPnl ? moneyIn(row.realizedPnl, row.currency) : "—"}</td>
                <td className={row.unrealizedPnl == null ? "" : tone(row.unrealizedPnl)}>{moneyIn(row.unrealizedPnl, row.currency)}</td>
                <td>{num(row.pctAccount, 0, "%")}</td>
                <td>{moneyIn(row.qty * row.last, row.currency)}</td>
                <td className={row.stop == null && !row.core ? "down" : row.stop == null ? "faint" : ""}>
                  {row.stop == null ? (row.core ? "—" : "none") : px(row.stop)}
                  <BeMark row={row} />
                  {row.stop != null && row.uncovered && !row.core ? (
                    <span className="down" title={`${row.uncovered} of ${row.qty} shares have no protective stop`}> −{row.uncovered} sh</span>
                  ) : null}
                </td>
                <td className={row.stopPct != null && row.stopPct <= 0 ? "up" : ""}>{stopPctLabel(row.stopPct)}</td>
                <td className={row.openRisk != null && row.openRisk <= 0 ? "up" : ""}>{openRiskLabel(row.openRisk, row.currency)}</td>
                <td>{row.riskR == null ? "—" : num(row.riskR, 2)}</td>
                <td className={row.belowEma20 ? "down" : row.belowEma10 ? "flat" : "up"}>
                  {row.belowEma20 ? "< 20E" : row.belowEma10 ? "< 10E" : row.belowEma10 == null ? "—" : "above"}
                </td>
              </tr>
            ))}
          </tbody>
          <PositionTotals rows={props.rows} />
        </table>
      )}
    </ScrollList>
  );
}

/** "$21.84" at risk, "+$25.96" once the stop is over cost and locks in profit. */
function openRiskLabel(value: number | null | undefined, currency?: string): string {
  if (value == null) return "—";
  return value < 0 ? `+${moneyIn(-value, currency)}` : moneyIn(value, currency);
}

const sum = (values: (number | null | undefined)[]) => values.reduce<number>((total, value) => total + (value ?? 0), 0);

/**
 * Totals under the positions. Money columns are summed per trading currency, so euros never land in the
 * dollar figure; the first row also carries the currency-free columns (R, share of account, risk).
 */
function PositionTotals(props: { rows: Position[] }) {
  if (props.rows.length < 2) return null;
  const groups = new Map<string, Position[]>();
  for (const row of props.rows) {
    const currency = row.currency || "USD";
    groups.set(currency, [...(groups.get(currency) ?? []), row]);
  }
  const currencies = [...groups.keys()].sort((a, b) => (a === "USD" ? -1 : b === "USD" ? 1 : a.localeCompare(b)));
  const mixed = currencies.length > 1;
  const risked = props.rows.filter((row) => row.riskR != null);
  return (
    <tfoot>
      {currencies.map((currency, index) => {
        const rows = groups.get(currency)!;
        const first = index === 0;
        const open = sum(rows.map((row) => row.openPnl));
        const day = rows.some((row) => row.dayPnl != null) ? sum(rows.map((row) => row.dayPnl)) : null;
        const realized = sum(rows.map((row) => row.realizedPnl));
        const unrealized = rows.some((row) => row.unrealizedPnl != null) ? sum(rows.map((row) => row.unrealizedPnl)) : null;
        // Locked-in profit on one trade does not cancel the risk on another, so only the losing side is added.
        const openRisk = rows.some((row) => row.openRisk != null) ? sum(rows.map((row) => Math.max(0, row.openRisk ?? 0))) : null;
        const openR = sum(props.rows.map((row) => row.openR));
        return (
          <tr key={currency} className="totals">
            <td title={mixed ? `Totals for the ${rows.length} ${currency} ${rows.length === 1 ? "holding" : "holdings"}, in ${currency}` : undefined}>
              Total
              {mixed ? <span className="ccy">{currency}</span> : null}
            </td>
            <td />
            <td />
            <td />
            <td />
            <td />
            <td className={tone(open)}>{moneyIn(open, currency)}</td>
            <td className={day == null ? "" : tone(day)}>{moneyIn(day, currency)}</td>
            <td className={first ? tone(openR) : ""}>{first ? signed(openR) : ""}</td>
            <td className={realized ? tone(realized) : "faint"}>{realized ? moneyIn(realized, currency) : "—"}</td>
            <td className={unrealized == null ? "" : tone(unrealized)}>{moneyIn(unrealized, currency)}</td>
            <td>{first ? num(sum(props.rows.map((row) => row.pctAccount)), 0, "%") : ""}</td>
            <td>{moneyIn(sum(rows.map((row) => row.qty * row.last)), currency)}</td>
            <td />
            <td />
            <td title="Open risk of the trades whose stop is under cost. Locked-in profit is not subtracted">{moneyIn(openRisk, currency)}</td>
            <td>{first ? (risked.length ? num(sum(risked.map((row) => row.riskR)), 2) : "—") : ""}</td>
            <td />
          </tr>
        );
      })}
    </tfoot>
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
  const { sorted, th } = useSort(
    "desk.sort.orders",
    {
      status: (row: WorkingOrder | PastOrder) => row.status,
      symbol: (row) => row.symbol,
      side: (row) => row.side,
      qty: (row) => row.qty,
      type: (row) => row.type,
      price: (row) => ("time" in row && row.fillPrice ? row.fillPrice : orderPrice(row)),
      tif: (row) => row.tif,
      label: (row) => ("time" in row ? row.time : row.label),
    },
    items,
  );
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
      <ScrollList
        items={sorted}
        empty={<p className="empty">{open ? "No open orders." : "No finished orders yet today."}</p>}
      >
        {(visible) => (
          <table>
            <thead>
              <tr>
                {th("status", "Status")}
                {th("symbol", "Symbol")}
                {th("side", "Side")}
                {th("qty", "Qty")}
                {th("type", "Type")}
                {th("price", "Price")}
                {th("tif", "TIF")}
                {th("label", open ? "Label" : "Time")}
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
      </ScrollList>
    </div>
  );
}

function Fills(props: { rows: Fill[] }) {
  const { sorted, th } = useSort(
    "desk.sort.fills",
    {
      time: (row: Fill) => row.time,
      symbol: (row) => row.symbol,
      side: (row) => row.side,
      qty: (row) => row.qty,
      price: (row) => row.price,
      pnl: (row) => row.pnl,
    },
    props.rows,
  );
  return (
    <ScrollList items={sorted} empty={<p className="empty">No fills yet.</p>}>
      {(visible) => (
        <table>
          <thead>
            <tr>
              {th("time", "Time")}
              {th("symbol", "Symbol")}
              {th("side", "Side")}
              {th("qty", "Qty")}
              {th("price", "Price")}
              {th("pnl", "P/L", "Realized P/L of a closing fill, net of commission")}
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
                <td className={row.pnl == null ? "faint" : tone(row.pnl)}>{row.pnl == null ? "—" : money(row.pnl)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </ScrollList>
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

function AccountPanel(props: { account: Account }) {
  const a = props.account;
  return (
    <dl className="account-grid wide">
      <Row label="Day P&L" value={`${money(a.dayPnl)} · ${signed(a.dayR)}R`} tone={tone(a.dayPnl)} />
      <Row label="Unrealized" value={money(a.unrealized)} tone={tone(a.unrealized)} />
      <Row label="Realized" value={money(a.realized)} tone={tone(a.realized)} />
      <Row label="Net liquidation" value={money(a.netLiq)} />
      <Row label="Cash" value={money(a.cash)} />
      <Row label="Buying power" value={money(a.buyingPower)} />
      <Row label="Excess liquidity" value={money(a.excessLiquidity)} />
      <Row label="1R" value={money(a.rDollars)} />
    </dl>
  );
}

/** Flatten and close-all stay one click away. On touch screens close-all needs a deliberate hold. */
function Exits(props: {
  symbol: string;
  held: boolean;
  any: boolean;
  ready: boolean;
  keys: Record<string, string>;
  onFlatten: () => void;
  onPanic: () => void;
}) {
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

  return (
    <div className="exits">
      <button className="btn sell slim" disabled={!props.ready || !props.held} onClick={props.onFlatten} title={`Sell all ${props.symbol} and cancel its orders`}>
        Flatten {props.symbol} {props.keys.flatten ? <kbd>{props.keys.flatten}</kbd> : null}
      </button>
      <button
        className={`btn panic slim ${holding ? "holding" : ""}`}
        disabled={!props.ready || !props.any}
        title="Close every position and cancel every order"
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
        {props.keys.panic ? <kbd>{props.keys.panic}</kbd> : null}
      </button>
    </div>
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

/** BE once the stop sits at or over cost: the trade can no longer lose. Shows the R the stop locks in. */
export function BeMark({ row }: { row: Position }) {
  if (!row.breakeven) return null;
  const locked = row.lockedR ?? 0;
  return (
    <span className="be-mark" title={locked > 0 ? `Stop locks in ${num(locked, 2)}R` : "Stop at breakeven: this trade can no longer lose"}>
      {locked > 0.004 ? `+${num(locked, 1)}R` : "BE"}
    </span>
  );
}

const SHORT_DATE = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
const LONG_DATE = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "2-digit", timeZone: "UTC" });

/** "Oct 14" this year, "Oct 14, 25" for an earlier year, "—" when unknown. openedDay is a New York date (YYYY-MM-DD). */
function boughtLabel(openedDay?: string): string {
  if (!openedDay) return "—";
  const day = new Date(`${openedDay}T00:00:00Z`);
  if (Number.isNaN(day.getTime())) return "—";
  return day.getUTCFullYear() === new Date().getFullYear() ? SHORT_DATE.format(day) : LONG_DATE.format(day);
}
