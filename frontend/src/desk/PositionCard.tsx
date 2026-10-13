import type { Position, Quote, WorkingOrder } from "./types";
import { money, pct, px, signed, tone } from "./format";

type Props = {
  symbol: string;
  quote: Quote | undefined;
  position: Position | undefined;
  orders: WorkingOrder[];
  shares: string;
  price: string;
  side: "BUY" | "SELL";
  orderType: "MKT" | "LMT" | "STP";
  setShares: (value: string) => void;
  setPrice: (value: string) => void;
  setSide: (value: "BUY" | "SELL") => void;
  setOrderType: (value: "MKT" | "LMT" | "STP") => void;
  onAction: (action: string) => void;
  onManual: () => void;
  onCancel: (id: string) => void;
  ready: boolean;
};

function KeyButton(props: {
  label: string;
  keys?: string;
  kind?: string;
  title?: string;
  disabled?: boolean;
  onClick: () => void;
}) {
  return (
    <button className={props.kind ?? "ghost"} title={props.title} disabled={props.disabled} onClick={props.onClick}>
      <span>{props.label}</span>
      {props.keys ? <kbd>{props.keys}</kbd> : null}
    </button>
  );
}

export function PositionCard(props: Props) {
  const position = props.position;
  const flat = !position;
  return (
    <aside className="rail" id="position-card">
      <div className="stats">
        <div className="symbol-row">
          <strong>{props.symbol}</strong>
          <span className={flat ? "flat-pill" : "long-pill"}>{flat ? "Flat" : "Long"}</span>
          {props.quote ? <span className="spread">Spread {px((props.quote.ask ?? 0) - (props.quote.bid ?? 0))}</span> : null}
        </div>
        {position ? (
          <dl className="facts">
            <div>
              <dt>Of account</dt>
              <dd>{pct(position.pctAccount)}</dd>
            </div>
            <div>
              <dt>Shares</dt>
              <dd>{position.qty.toLocaleString("en-US")}</dd>
            </div>
            <div>
              <dt>Average</dt>
              <dd>{px(position.avgCost)}</dd>
            </div>
            <div>
              <dt>Stop</dt>
              <dd>{px(position.stop)}</dd>
            </div>
            <div>
              <dt>Open</dt>
              <dd className={tone(position.openPnl)}>
                {money(position.openPnl)} {pct(position.openPnlPct)} {signed(position.openR)}R
              </dd>
            </div>
            <div>
              <dt>Risk</dt>
              <dd>
                {money(position.riskDollars)} {pct(position.riskPct)}{" "}
                {position.riskR == null ? "" : `${signed(position.riskR)}R`}
              </dd>
            </div>
          </dl>
        ) : (
          <p className="quiet">No long position. Sell actions stay off.</p>
        )}
      </div>

      <div className="group">
        <h2>Buy the risk</h2>
        <div className="grid-2">
          <KeyButton label="$100 at low" keys="Ctrl+2" kind="buy" disabled={!props.ready} onClick={() => props.onAction("buy_100_lod")} />
          <KeyButton label="$50 at low" keys="Ctrl+3" kind="buy" disabled={!props.ready} onClick={() => props.onAction("buy_50_lod")} />
          <KeyButton label="$50 at mid" keys="F11" kind="buy" disabled={!props.ready} onClick={() => props.onAction("buy_50_mid")} />
          <KeyButton label="$100 at mid" keys="Ctrl+Y" kind="buy" disabled={!props.ready} onClick={() => props.onAction("buy_100_mid")} />
        </div>
      </div>

      <div className="group">
        <h2>Stops</h2>
        <div className="grid-3">
          <KeyButton label="At low" keys="Ctrl+7" kind="stop" disabled={!props.ready || flat} onClick={() => props.onAction("stop_lod")} />
          <KeyButton label="At cost" keys="Ctrl+Z" kind="stop" disabled={!props.ready || flat} onClick={() => props.onAction("stop_be")} />
          <KeyButton
            label="At mid"
            keys="Ctrl+X"
            kind="stop"
            title="The DAS name is Stop to HOD. The price is the midpoint minus one cent."
            disabled={!props.ready || flat}
            onClick={() => props.onAction("stop_mid")}
          />
        </div>
      </div>

      <div className="group">
        <h2>Scale out</h2>
        <div className="grid-3">
          <KeyButton label="20%" disabled={!props.ready || flat} onClick={() => props.onAction("trim_20")} />
          <KeyButton label="33%" keys="Ctrl+5" kind="sell" disabled={!props.ready || flat} onClick={() => props.onAction("sell_33")} />
          <KeyButton label="50% near last" keys="Ctrl+6" kind="sell" disabled={!props.ready || flat} onClick={() => props.onAction("sell_50_last")} />
          <KeyButton label="70% then stop" keys="Ctrl+4" kind="sell" disabled={!props.ready || flat} onClick={() => props.onAction("sell_70")} />
          <KeyButton label="Trim at click" disabled={!props.ready || flat} onClick={() => props.onAction("arm_trim")} />
          <KeyButton label="Move stop" disabled={!props.ready || flat || !position?.stopOrderId} onClick={() => props.onAction("arm_move")} />
        </div>
      </div>

      <div className="group">
        <h2>At the quote</h2>
        <div className="grid-2">
          <KeyButton label="Buy" kind="buy" disabled={!props.ready} onClick={() => props.onAction("buy")} />
          <KeyButton label="Add" kind="buy" disabled={!props.ready || flat} onClick={() => props.onAction("pyramid")} />
          <KeyButton label="Sell 50% at bid" kind="sell" disabled={!props.ready || flat} onClick={() => props.onAction("sell_50")} />
          <KeyButton label="Sell 100% at bid" kind="sell" disabled={!props.ready || flat} onClick={() => props.onAction("sell_100")} />
        </div>
      </div>

      <form
        className="manual"
        onSubmit={(event) => {
          event.preventDefault();
          props.onManual();
        }}
      >
        <h2>Manual order</h2>
        <div className="manual-row">
          <select aria-label="Side" value={props.side} onChange={(event) => props.setSide(event.target.value as "BUY" | "SELL")}>
            <option>BUY</option>
            <option>SELL</option>
          </select>
          <input aria-label="Shares" inputMode="numeric" value={props.shares} onChange={(event) => props.setShares(event.target.value)} />
          <select
            aria-label="Order type"
            value={props.orderType}
            onChange={(event) => props.setOrderType(event.target.value as "MKT" | "LMT" | "STP")}
          >
            <option>MKT</option>
            <option>LMT</option>
            <option>STP</option>
          </select>
          <input aria-label="Price" inputMode="decimal" value={props.price} onChange={(event) => props.setPrice(event.target.value)} />
          <button className="buy" type="submit" disabled={!props.ready}>
            Send
          </button>
        </div>
      </form>

      <details className="more">
        <summary>More keys</summary>
        <div className="grid-2">
          <KeyButton label="Buy $10, stop $1" keys="Ctrl+P" kind="buy" disabled={!props.ready} onClick={() => props.onAction("buy_10")} />
          <KeyButton label="Freeroll add" keys="Ctrl+=" kind="buy" disabled={!props.ready || flat} onClick={() => props.onAction("freeroll")} />
          <KeyButton label="Test at open" keys="F10" disabled={!props.ready} onClick={() => props.onAction("test_open")} />
          <KeyButton label="Cancel symbol" keys="Ctrl+C" disabled={!props.ready} onClick={() => props.onAction("cancel")} />
        </div>
      </details>

      <div className="group">
        <h2>Working</h2>
        {props.orders.length === 0 ? <p className="quiet">No working orders.</p> : null}
        <ul className="orders">
          {props.orders.map((order) => (
            <li key={order.id}>
              <span>
                {order.side} {order.qty} {order.type}{" "}
                {px(order.type === "STP" ? order.stopPrice : order.limitPrice)} {order.status}
              </span>
              <button className="text" onClick={() => props.onCancel(order.id)} disabled={!props.ready}>
                Cancel
              </button>
            </li>
          ))}
        </ul>
      </div>
    </aside>
  );
}
