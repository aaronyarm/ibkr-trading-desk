import { useEffect, useRef, useState } from "react";
import type { Account, DeskState, Fill, Position, Quote, WorkingOrder } from "./types";
import { money, pct, px, signed, tone } from "./format";

type Tab = "positions" | "orders" | "activity" | "tape";

const NEW_LIST = "__new__";
const HOLD_MS = 700;

type Props = {
  state: DeskState;
  quotes: Map<string, Quote>;
  onSymbol: (symbol: string) => void;
  onWatch: (op: string, name: string, symbol?: string) => void;
  onFlatten: () => void;
  onPanic: () => void;
  ready: boolean;
};

export function BottomDock(props: Props) {
  const [tab, setTab] = useState<Tab>("positions");
  const [listName, setListName] = useState("Main");
  const [symbol, setSymbol] = useState("");
  const lists = Object.keys(props.state.lists).filter((name) => name !== "Markets");
  const shownList = lists.includes(listName) ? listName : lists[0] ?? "Main";
  const activeList = props.state.lists[shownList] ?? [];
  const markets = props.state.lists.Markets ?? [];

  return (
    <div className="bottom">
      <section className="lists">
        <div className="markets">
          {markets.map((item) => {
            const quote = props.quotes.get(item);
            return (
              <button key={item} className="market" onClick={() => props.onSymbol(item)}>
                <span>{item}</span>
                <span>{quote ? px(quote.last) : "—"}</span>
                <span className={tone(quote?.changePct)}>{quote ? pct(quote.changePct) : ""}</span>
              </button>
            );
          })}
        </div>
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
            onSubmit={(event) => {
              event.preventDefault();
              if (!symbol.trim()) return;
              props.onWatch("add", shownList, symbol.trim().toUpperCase());
              setSymbol("");
            }}
          >
            <input
              aria-label="Add symbol"
              placeholder="Add"
              value={symbol}
              onChange={(event) => setSymbol(event.target.value)}
            />
          </form>
        </div>
        <ul className="watch">
          {activeList.map((item) => {
            const quote = props.quotes.get(item);
            return (
              <li key={item}>
                <button onClick={() => props.onSymbol(item)}>
                  <span>{item}</span>
                  <span>{quote ? px(quote.last) : "—"}</span>
                  <span className={tone(quote?.changePct)}>{quote ? pct(quote.changePct) : ""}</span>
                </button>
                <button
                  className="remove"
                  aria-label={`Remove ${item} from ${shownList}`}
                  title="Remove"
                  onClick={() => props.onWatch("remove", shownList, item)}
                >
                  ×
                </button>
              </li>
            );
          })}
        </ul>
      </section>

      <section className="table-wrap">
        <div className="tabs" role="tablist">
          {(["positions", "orders", "activity", "tape"] as Tab[]).map((item) => (
            <button key={item} role="tab" aria-selected={tab === item} className={tab === item ? "on" : ""} onClick={() => setTab(item)}>
              {item}
            </button>
          ))}
        </div>
        {tab === "positions" ? <Positions rows={props.state.positions} onSymbol={props.onSymbol} /> : null}
        {tab === "orders" ? <Orders rows={props.state.orders} /> : null}
        {tab === "activity" ? <Activity rows={props.state.fills} /> : null}
        {tab === "tape" ? (
          <Tape
            prints={props.state.tape}
            bids={props.state.depth.bids}
            asks={props.state.depth.asks}
            depthError={props.state.depthError}
            tapeError={props.state.tapeError}
          />
        ) : null}
      </section>

      <AccountPanel
        account={props.state.account}
        ready={props.ready}
        onFlatten={props.onFlatten}
        onPanic={props.onPanic}
      />
    </div>
  );
}

function Positions(props: { rows: Position[]; onSymbol: (symbol: string) => void }) {
  return (
    <table>
      <thead>
        <tr>
          <th>Symbol</th>
          <th>Qty</th>
          <th>Avg</th>
          <th>Last</th>
          <th>Open</th>
          <th>Open %</th>
          <th>Account</th>
          <th>Stop</th>
          <th>Risk</th>
        </tr>
      </thead>
      <tbody>
        {props.rows.map((row) => (
          <tr key={row.symbol} onClick={() => props.onSymbol(row.symbol)}>
            <td>{row.symbol}</td>
            <td>{row.qty}</td>
            <td>{px(row.avgCost)}</td>
            <td>{px(row.last)}</td>
            <td className={tone(row.openPnl)}>{money(row.openPnl)}</td>
            <td className={tone(row.openPnlPct)}>{pct(row.openPnlPct)}</td>
            <td>{pct(row.pctAccount)}</td>
            <td>{px(row.stop)}</td>
            <td>{money(row.riskDollars)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Orders(props: { rows: WorkingOrder[] }) {
  return (
    <table>
      <thead>
        <tr>
          <th>Symbol</th>
          <th>Side</th>
          <th>Qty</th>
          <th>Type</th>
          <th>Price</th>
          <th>Status</th>
        </tr>
      </thead>
      <tbody>
        {props.rows.map((row) => (
          <tr key={row.id}>
            <td>{row.symbol}</td>
            <td>{row.side}</td>
            <td>{row.qty}</td>
            <td>{row.type}</td>
            <td>{px(row.type === "STP" ? row.stopPrice : row.limitPrice)}</td>
            <td>{row.status}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Activity(props: { rows: Fill[] }) {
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
            <td>{row.time}</td>
            <td>{row.symbol}</td>
            <td>{row.side}</td>
            <td>{row.qty}</td>
            <td>{px(row.price)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Tape(props: {
  prints: DeskState["tape"];
  bids: DeskState["depth"]["bids"];
  asks: DeskState["depth"]["asks"];
  depthError: string;
  tapeError: string;
}) {
  return (
    <div className="tape">
      {props.depthError || props.tapeError ? <p className="quiet">{props.depthError || props.tapeError}</p> : null}
      <div>
        <h2>Book</h2>
        <ul>
          {props.asks.slice().reverse().map((level) => (
            <li key={`a${level.price}`} className="down">
              <span>{px(level.price)}</span>
              <span>{level.size}</span>
            </li>
          ))}
          {props.bids.map((level) => (
            <li key={`b${level.price}`} className="up">
              <span>{px(level.price)}</span>
              <span>{level.size}</span>
            </li>
          ))}
        </ul>
      </div>
      <div>
        <h2>Time and sales</h2>
        <ul>
          {props.prints.map((print, index) => (
            <li key={`${print.time}-${index}`} className={print.side === "buy" ? "up" : print.side === "sell" ? "down" : "flat"}>
              <span>{print.time}</span>
              <span>{px(print.price)}</span>
              <span>{print.size}</span>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}

function AccountPanel(props: {
  account: Account;
  ready: boolean;
  onFlatten: () => void;
  onPanic: () => void;
}) {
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

  return (
    <section className="account">
      <dl>
        <div>
          <dt>Net liquidation</dt>
          <dd>{money(props.account.netLiq)}</dd>
        </div>
        <div>
          <dt>Cash</dt>
          <dd>{money(props.account.cash)}</dd>
        </div>
        <div>
          <dt>Buying power</dt>
          <dd>{money(props.account.buyingPower)}</dd>
        </div>
        <div>
          <dt>Excess liquidity</dt>
          <dd>{money(props.account.excessLiquidity)}</dd>
        </div>
        <div>
          <dt>Day</dt>
          <dd className={tone(props.account.dayPnl)}>
            {money(props.account.dayPnl)} {signed(props.account.dayR)}R
          </dd>
        </div>
        <div>
          <dt>Unrealized</dt>
          <dd className={tone(props.account.unrealized)}>{money(props.account.unrealized)}</dd>
        </div>
        <div>
          <dt>Realized</dt>
          <dd className={tone(props.account.realized)}>{money(props.account.realized)}</dd>
        </div>
      </dl>
      <p className="quiet">1R is {money(props.account.rDollars)}</p>
      <button className="sell wide" disabled={!props.ready} onClick={props.onFlatten}>
        Flatten <kbd>Ctrl+9</kbd>
      </button>
      <button
        className="ghost wide"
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
        {armed ? "Release to close all" : holding ? "Keep holding…" : "Panic"} <kbd>Ctrl+Q</kbd>
      </button>
    </section>
  );
}
