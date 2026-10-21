import { useState } from "react";
import type { Macro, PriceAlert, TelegramPrefs } from "./types";

// Alerts run on the server against live quotes and go to Telegram, even with this page closed.
const KINDS: { kind: PriceAlert["kind"]; label: string; unit: string }[] = [
  { kind: "above", label: "Price at or over", unit: "$" },
  { kind: "below", label: "Price at or under", unit: "$" },
  { kind: "orh1", label: "Breaks 1 min ORH", unit: "" },
  { kind: "orh5", label: "Breaks 5 min ORH", unit: "" },
  { kind: "chg_up", label: "Up today by", unit: "%" },
  { kind: "chg_down", label: "Down today by", unit: "%" },
  { kind: "rvol", label: "RVOL at or over", unit: "×" },
  { kind: "time", label: "At time (New York)", unit: "time" },
];

const ACTIONS: { action: string; label: string; timeOnly?: boolean; noSymbol?: boolean }[] = [
  { action: "", label: "Just alert" },
  { action: "buy_orh_5", label: "Buy over 5 min ORH" },
  { action: "buy_orh_1", label: "Buy over 1 min ORH" },
  { action: "buy_orh_5_50", label: "Buy ½R over 5 min ORH" },
  { action: "buy_orh_1_50", label: "Buy ½R over 1 min ORH" },
  { action: "buy_100_lod", label: "Buy 1R, stop under LOD" },
  { action: "buy_50_lod", label: "Buy ½R, stop under LOD" },
  { action: "buy_100_mid", label: "Buy 1R, stop under midpoint" },
  { action: "buy_100_l3", label: "Buy 1R, stop under 3-day low" },
  { action: "cancel_entries", label: "Cancel unfilled entries", noSymbol: true },
  { action: "close_check", label: "Send a position check", timeOnly: true, noSymbol: true },
];

const SOUND_KEY = "desk.alertSound";

export function soundOn(): boolean {
  try {
    return window.localStorage.getItem(SOUND_KEY) !== "off";
  } catch {
    return true;
  }
}

/** A short two-tone chime for a fired alert. */
export function chime(): void {
  if (!soundOn()) return;
  try {
    const context = new AudioContext();
    [880, 1320].forEach((frequency, index) => {
      const tone = context.createOscillator();
      const gain = context.createGain();
      tone.frequency.value = frequency;
      gain.gain.setValueAtTime(0.0001, context.currentTime + index * 0.14);
      gain.gain.exponentialRampToValueAtTime(0.18, context.currentTime + index * 0.14 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, context.currentTime + index * 0.14 + 0.22);
      tone.connect(gain).connect(context.destination);
      tone.start(context.currentTime + index * 0.14);
      tone.stop(context.currentTime + index * 0.14 + 0.25);
    });
    window.setTimeout(() => context.close(), 800);
  } catch {
    // No audio in this browser; the toast still shows.
  }
}

type Props = {
  alerts: PriceAlert[];
  symbol: string;
  epOrh: boolean;
  onAdd: (alert: { symbol: string; kind: PriceAlert["kind"]; value: number | string | null; repeat: boolean; action: string; confirm: boolean }) => void;
  macros: Macro[];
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
  const [repeat, setRepeat] = useState(false);
  const [action, setAction] = useState("");
  const [confirm, setConfirm] = useState(true);
  const [sound, setSound] = useState(soundOn);
  const spec = KINDS.find((item) => item.kind === kind)!;
  const actions = [
    ...ACTIONS.filter((item) => kind === "time" || !item.timeOnly),
    ...props.macros.map((macro) => ({ action: `macro:${macro.id}`, label: `Run button: ${macro.name}` })),
  ];
  const trades = action !== "" && action !== "close_check" && action !== "cancel_entries";
  const waiting = props.alerts.filter((alert) => alert.fired == null || alert.repeat);
  const fired = props.alerts.filter((alert) => alert.fired != null && !alert.repeat);

  return (
    <div className="alerts-panel">
      <form
        className="alert-form"
        onSubmit={(event) => {
          event.preventDefault();
          let amount: number | string | null = null;
          if (spec.unit === "time") {
            if (!/^\d{1,2}:\d{2}$/.test(value.trim())) return;
            amount = value.trim();
          } else if (spec.unit) {
            amount = Number(value);
            if (!(amount > 0)) return;
          }
          const noSymbol = ACTIONS.find((item) => item.action === action)?.noSymbol;
          const target = kind === "time" && noSymbol && !symbol ? "" : (symbol || props.symbol).toUpperCase();
          props.onAdd({ symbol: target, kind, value: amount, repeat: kind === "time" ? true : repeat, action, confirm });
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
          <input
            className="num"
            aria-label="Alert value"
            inputMode={spec.unit === "time" ? "text" : "decimal"}
            placeholder={spec.unit === "$" ? "Price" : spec.unit === "time" ? "15:50" : spec.unit}
            value={value}
            onChange={(event) => setValue(event.target.value)}
          />
        ) : null}
        <select aria-label="Then" value={action} onChange={(event) => setAction(event.target.value)} title="What the desk does when the alert fires">
          {actions.map((item) => (
            <option key={item.action} value={item.action}>
              {item.action ? `Then: ${item.label}` : item.label}
            </option>
          ))}
        </select>
        {trades ? (
          <label className="alert-opt" title="Off: the desk trades the moment the alert fires, without asking">
            <input type="checkbox" checked={confirm} onChange={(event) => setConfirm(event.target.checked)} /> Ask me first
          </label>
        ) : null}
        {kind !== "time" ? (
          <label className="alert-opt" title="Fire again each time the condition comes back after clearing">
            <input type="checkbox" checked={repeat} onChange={(event) => setRepeat(event.target.checked)} /> Repeat
          </label>
        ) : null}
        <button className="btn primary" type="submit">
          Add alert
        </button>
        <label className="alert-opt" title="Play a chime on this page when an alert fires">
          <input
            type="checkbox"
            checked={sound}
            onChange={(event) => {
              setSound(event.target.checked);
              try {
                window.localStorage.setItem(SOUND_KEY, event.target.checked ? "on" : "off");
              } catch {
                // Storage refused: the choice lasts for this visit.
              }
              if (event.target.checked) chime();
            }}
          />{" "}
          Sound
        </label>
        <label className="alert-ep" title="Every name the EP feed adds gets a 5 min opening range high alert">
          <input type="checkbox" checked={props.epOrh} onChange={(event) => props.onEpOrh(event.target.checked)} /> ORH alerts for EP gappers
        </label>
      </form>
      <div className="alert-presets">
        <span className="faint">Timed rules:</span>
        <button
          className="link"
          title="Every weekday at 10:30 New York, cancel buy orders that have not filled (e.g. ORH entries that never triggered)"
          onClick={() => props.onAdd({ symbol: "", kind: "time", value: "10:30", repeat: true, action: "cancel_entries", confirm: false })}
        >
          Cancel unfilled entries at 10:30
        </button>
        <button
          className="link"
          title="Every weekday at 15:45 New York, Telegram a check of each position: day in trade, R, stop, under 10/20 EMA, no stop"
          onClick={() => props.onAdd({ symbol: "", kind: "time", value: "15:45", repeat: true, action: "close_check", confirm: false })}
        >
          Position check at 15:45
        </button>
      </div>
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
                <td className={alert.fired && !alert.repeat ? "up" : "flat"}>{alert.repeat ? (alert.fired ? "Repeats · fired" : "Repeats") : alert.fired ? "Fired" : "Waiting"}</td>
                <td>
                  {alert.symbol ? (
                    <button className="link" onClick={() => props.onSymbol(alert.symbol)}>
                      {alert.symbol}
                    </button>
                  ) : (
                    <span className="faint">All</span>
                  )}
                </td>
                <td>
                  {alert.symbol ? alert.text.replace(`${alert.symbol} `, "") : alert.text}
                  {alert.actionText ? <span className="alert-action"> → {alert.actionText}{alert.confirm ? " (asks first)" : ""}</span> : null}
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
