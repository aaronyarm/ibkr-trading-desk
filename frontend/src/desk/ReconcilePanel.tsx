import { useEffect, useState } from "react";
import type { Reconcile } from "./types";

type Item = Reconcile["items"][number];
type Control = (message: Record<string, unknown>) => unknown;

const TITLES: Record<string, string> = {
  bare: "URGENT: shares may have no stop",
  count: "Check your share count",
  "stop-size": "Check your stops",
};

/** IBKR's list leaves out a holding or an order. Two separate presses, each showing both counts, before the desk
 *  takes IBKR's count over. A changed number starts again from the first press. */
function AcceptCount({ item, control }: { item: Item; control: Control }) {
  const { symbol, told, expected } = item;
  const names = (item.orders ?? []).map((number) => `#${number}`).join(", ");
  const [asking, setAsking] = useState(false);
  useEffect(() => setAsking(false), [symbol, told, expected, names]);
  const counts = `IBKR reports ${told}, the desk expected ${expected}.`;
  if (!asking) {
    return (
      <button className="btn ghost" onClick={() => setAsking(true)}>
        {names ? `Order ${names} is really gone…` : `IBKR is right about ${symbol}…`}
      </button>
    );
  }
  return (
    <div className="reconcile-ask" role="group" aria-label={`Confirm the ${symbol} count`}>
      <p>
        <strong>{counts}</strong> First look in TWS or IBKR Mobile. Do you really hold {told} {symbol} shares? The desk will use {told}
        {told === 0 ? " and will not sell or protect any" : ""}. No stop is cancelled.
        {names ? <strong> Is order {names} really gone there too? If it still works, a sell from the desk could sell the same shares twice.</strong> : null}
      </p>
      <button className="btn ghost" onClick={() => setAsking(false)}>
        No, keep waiting
      </button>
      <button
        className="btn danger"
        onClick={() => {
          setAsking(false);
          control({ type: "countAccept", symbol, told, expected, orders: item.orders ?? [], confirmed: true });
        }}
      >
        I checked IBKR: {names ? `${names} is gone, ` : ""}use {told}
      </button>
    </div>
  );
}

export function ReconcilePanel({ report, control, onSymbol, onOrders }: {
  report: Reconcile;
  control: Control;
  onSymbol: (symbol: string) => void;
  onOrders: () => void;
}) {
  const stays = report.items.some((item) => item.kind === "bare" || item.kind === "count");
  return (
    <div className="reconcile" role="alertdialog" aria-label="Changes while away">
      <div className="reconcile-head">
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
          <path d="M12 9v4M12 17h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z" />
        </svg>
        <strong>{TITLES[report.items[0]?.kind ?? ""] ?? `Account changed ${report.when}`}</strong>
        <span className="faint">{report.account}</span>
      </div>
      <ul>
        {report.items.slice(0, 8).map((item) => (
          <li key={`${item.kind}:${item.symbol}:${item.ref}:${item.text}`} className={item.kind} onClick={() => item.symbol && onSymbol(item.symbol)}>
            {item.text}
            {item.kind === "count" && item.told !== undefined && item.expected !== undefined ? (
              <div onClick={(event) => event.stopPropagation()}>
                <AcceptCount item={item} control={control} />
              </div>
            ) : null}
          </li>
        ))}
      </ul>
      {report.items.length > 8 ? <p className="quiet">and {report.items.length - 8} more in the Log tab</p> : null}
      {stays ? <p className="quiet">Got it hides the other lines. Urgent and share count lines stay until they are solved.</p> : null}
      <div className="reconcile-foot">
        <button className="btn ghost" onClick={onOrders}>
          Show orders
        </button>
        <button className="btn primary" onClick={() => control({ type: "reconcileAck" })}>
          Got it
        </button>
      </div>
    </div>
  );
}
