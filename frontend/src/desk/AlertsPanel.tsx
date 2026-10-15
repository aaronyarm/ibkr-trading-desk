import { useState } from "react";
import type { PriceAlert, TelegramPrefs } from "./types";

// Alerts run on the server against live quotes and go to Telegram, even with this page closed.
const KINDS: { kind: PriceAlert["kind"]; label: string; unit: string }[] = [
  { kind: "above", label: "Price at or over", unit: "$" },
  { kind: "below", label: "Price at or under", unit: "$" },
  { kind: "orh1", label: "Breaks 1 min ORH", unit: "" },
  { kind: "orh5", label: "Breaks 5 min ORH", unit: "" },
  { kind: "chg_up", label: "Up today by", unit: "%" },
  { kind: "chg_down", label: "Down today by", unit: "%" },
  { kind: "rvol", label: "RVOL at or over", unit: "×" },
];

type Props = {
  alerts: PriceAlert[];
  symbol: string;
  epOrh: boolean;
  onAdd: (symbol: string, kind: PriceAlert["kind"], value: number | null) => void;
  onDelete: (id: number) => void;
  onClearFired: () => void;
  onEpOrh: (on: boolean) => void;
  onSymbol: (symbol: string) => void;
  telegram?: TelegramPrefs;
  onTelegram: (off: string[]) => void;
};

function clock(stamp: number | null): string {
  if (!stamp) return "";
  return new Date(stamp * 1000).toLocaleString("en-US", { timeZone: "America/New_York", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });
}

export function AlertsPanel(props: Props) {
  const [symbol, setSymbol] = useState("");
  const [kind, setKind] = useState<PriceAlert["kind"]>("above");
  const [value, setValue] = useState("");
  const spec = KINDS.find((item) => item.kind === kind)!;
  const waiting = props.alerts.filter((alert) => alert.fired == null);
  const fired = props.alerts.filter((alert) => alert.fired != null);

  return (
    <div className="alerts-panel">
      <form
        className="alert-form"
        onSubmit={(event) => {
          event.preventDefault();
          const amount = spec.unit ? Number(value) : null;
          if (spec.unit && !(amount && amount > 0)) return;
          props.onAdd((symbol || props.symbol).toUpperCase(), kind, amount);
          setValue("");
        }}
      >
        <input aria-label="Alert symbol" placeholder={props.symbol} value={symbol} spellCheck={false} onChange={(event) => setSymbol(event.target.value.toUpperCase())} />
        <select aria-label="Alert condition" value={kind} onChange={(event) => setKind(event.target.value as PriceAlert["kind"])}>
          {KINDS.map((item) => (
            <option key={item.kind} value={item.kind}>
              {item.label}
            </option>
          ))}
        </select>
        {spec.unit ? (
          <input className="num" aria-label="Alert value" inputMode="decimal" placeholder={spec.unit === "$" ? "Price" : spec.unit} value={value} onChange={(event) => setValue(event.target.value)} />
        ) : null}
        <button className="btn primary" type="submit">
          Add alert
        </button>
        <label className="alert-ep" title="Every name the EP feed adds gets a 5 min opening range high alert">
          <input type="checkbox" checked={props.epOrh} onChange={(event) => props.onEpOrh(event.target.checked)} /> ORH alerts for EP gappers
        </label>
      </form>
      {props.telegram ? (
        <div className="tg-prefs" role="group" aria-label="Telegram alerts">
          <span className="tg-title" title={props.telegram.enabled ? "Sent by @tradedesky_bot" : "Telegram is not set up on this desk"}>
            Telegram{props.telegram.enabled ? "" : " (not set up)"}
          </span>
          {Object.entries(props.telegram.categories).map(([key, label]) => {
            const on = !props.telegram!.off.includes(key);
            return (
              <label key={key} className={on ? "on" : ""}>
                <input
                  type="checkbox"
                  checked={on}
                  onChange={() => props.onTelegram(on ? [...props.telegram!.off, key] : props.telegram!.off.filter((item) => item !== key))}
                />
                {label}
              </label>
            );
          })}
          <span className="faint" title="Sent by the server watchdog, so they work even when the desk is down">Desk down and Gateway failure alerts always go out.</span>
        </div>
      ) : null}
      {props.alerts.length === 0 ? (
        <p className="empty">No alerts. Add one above, or press the bell on a chart and click a price.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Status</th>
              <th>Symbol</th>
              <th>Condition</th>
              <th>Set</th>
              <th>Fired</th>
              <th aria-label="Remove" />
            </tr>
          </thead>
          <tbody>
            {[...waiting, ...fired].map((alert) => (
              <tr key={alert.id} className={alert.fired ? "faint-row" : ""}>
                <td className={alert.fired ? "up" : "flat"}>{alert.fired ? "Fired" : "Waiting"}</td>
                <td>
                  <button className="link" onClick={() => props.onSymbol(alert.symbol)}>
                    {alert.symbol}
                  </button>
                </td>
                <td>
                  {alert.text.replace(`${alert.symbol} `, "")}
                  {alert.note ? <span className="faint"> · {alert.note}</span> : null}
                </td>
                <td className="faint">{clock(alert.created)}</td>
                <td>{alert.fired ? `${clock(alert.fired)} @ ${alert.firedPrice}` : "—"}</td>
                <td>
                  <button className="icon-btn sm" aria-label={`Remove alert on ${alert.symbol}`} title="Remove" onClick={() => props.onDelete(alert.id)}>
                    ✕
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {fired.length ? (
        <button className="btn ghost alert-clear" onClick={props.onClearFired}>
          Clear {fired.length} fired
        </button>
      ) : null}
    </div>
  );
}
