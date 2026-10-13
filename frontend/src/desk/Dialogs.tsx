import { useEffect, useRef, useState, type ReactNode } from "react";
import { money } from "./format";
import type { Settings } from "./types";

function Dialog(props: { open: boolean; title: string; onClose: () => void; children: ReactNode; foot?: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (props.open && !dialog.open) dialog.showModal();
    if (!props.open && dialog.open) dialog.close();
  }, [props.open]);
  return (
    <dialog ref={ref} onClose={props.onClose} onCancel={props.onClose}>
      <div className="dialog-head">
        <strong>{props.title}</strong>
        <button className="icon-btn" aria-label="Close" onClick={props.onClose}>
          ✕
        </button>
      </div>
      <div className="dialog-body">{props.children}</div>
      {props.foot ? <div className="dialog-foot">{props.foot}</div> : null}
    </dialog>
  );
}

export function SettingsDialog(props: {
  open: boolean;
  settings: Settings;
  onClose: () => void;
  onSave: (values: Settings) => void;
}) {
  const [draft, setDraft] = useState(() => toDraft(props.settings));
  useEffect(() => {
    if (props.open) setDraft(toDraft(props.settings));
  }, [props.open]); // eslint-disable-line react-hooks/exhaustive-deps

  const typed = Number(draft.tradingCapital) || 0;
  const live = props.settings.balance;
  const capital = typed > 0 ? (live > 0 ? Math.min(typed, live) : typed) : live;
  const pct = Number(draft.riskPct);
  const rValue = Number.isFinite(pct) ? (capital * pct) / 100 : 0;
  const capPct = Number(draft.maxPositionPct);
  const capValue = Number.isFinite(capPct) ? (capital * capPct) / 100 : 0;

  const field = (key: Exclude<keyof typeof draft, "confirmOrders">, label: string, hint: string) => (
    <label className="field">
      <span>{label}</span>
      <input
        className="num"
        inputMode="decimal"
        value={draft[key]}
        onChange={(event) => setDraft((current) => ({ ...current, [key]: event.target.value }))}
      />
      <small className="faint">{hint}</small>
    </label>
  );

  return (
    <Dialog
      open={props.open}
      title="Settings"
      onClose={props.onClose}
      foot={
        <>
          <button className="btn ghost" onClick={props.onClose}>
            Cancel
          </button>
          <button
            className="btn primary"
            onClick={() =>
              props.onSave({
                ...props.settings,
                tradingCapital: Number(draft.tradingCapital) || 0,
                riskPct: Number(draft.riskPct),
                maxPositionPct: Number(draft.maxPositionPct),
                maxShares: Number(draft.maxShares),
                maxNotional: Number(draft.maxNotional),
                maxLossR: Number(draft.maxLossR),
                maxLosers: Number(draft.maxLosers),
                confirmOrders: draft.confirmOrders,
              })
            }
          >
            Save
          </button>
        </>
      }
    >
      <div className="dialog-section first">
        <span className="label">Risk per trade</span>
        <div className="balance-row">
          <span>Account balance</span>
          <b className="num">{money(props.settings.balance)}</b>
          <small className="faint">{props.settings.balance ? "net liquidation, live" : ""}</small>
        </div>
        <div className="grid-3 fields">
          {field("tradingCapital", "Trading capital ($)", "0 = the whole balance")}
          {field("riskPct", "Risk per trade (%)", "Of trading capital")}
          {field("maxPositionPct", "Max position (%)", "Of capital. 100 = no cap")}
        </div>
        <div className="r-preview">
          <span>
            {money(capital)} × {Number.isFinite(pct) ? pct : 0}% =
          </span>
          <b className="num">1R = {money(rValue)}</b>
          <small className="faint">
            Risk keys use 1R or ½R.{" "}
            {capPct >= 100
              ? "No position cap: a tight stop can build a position as large as the size caps allow."
              : `A risk buy holds at most ${Number.isFinite(capPct) ? capPct : 0}% of capital (${money(capValue)}), so a wide stop can risk less than 1R.`}
          </small>
        </div>
      </div>
      <div className="dialog-section">
        <span className="label">Size caps</span>
        <div className="grid-2">
          {field("maxShares", "Max shares", "Per buy order")}
          {field("maxNotional", "Max order value", "Per buy order, in dollars")}
        </div>
      </div>
      <div className="dialog-section">
        <span className="label">Kill switch</span>
        <p className="quiet">Once a limit is hit, new entries stay off until tomorrow (New York time). Exits and stops always work.</p>
        <div className="grid-2">
          {field("maxLossR", "Max daily loss, in R", "0 turns it off")}
          {field("maxLosers", "Max losing trades", "Per day. 0 turns it off")}
        </div>
      </div>
      <label className="toggle">
        <input
          type="checkbox"
          checked={draft.confirmOrders}
          onChange={(event) => setDraft((current) => ({ ...current, confirmOrders: event.target.checked }))}
        />
        <span>
          Confirm before sending
          <small>Hotkeys and buttons show the plan first. Enter sends, Esc drops it. Flatten, panic and cancel never wait.</small>
        </span>
      </label>
    </Dialog>
  );
}

function toDraft(settings: Settings) {
  return {
    tradingCapital: String(settings.tradingCapital ?? 0),
    riskPct: String(settings.riskPct ?? 0.25),
    maxPositionPct: String(settings.maxPositionPct ?? 25),
    maxShares: String(settings.maxShares),
    maxNotional: String(settings.maxNotional),
    maxLossR: String(settings.maxLossR ?? 0),
    maxLosers: String(settings.maxLosers ?? 0),
    confirmOrders: settings.confirmOrders,
  };
}

const KEYS: [string, string][] = [
  ["F8 / F9", "Buy over the 1 / 5 min opening range high, stop under the low"],
  ["Ctrl+2 / Ctrl+3", "Risk $100 / $50, stop under the low of day"],
  ["Ctrl+Y / F11", "Risk $100 / $50, stop under the day's midpoint"],
  ["Ctrl+7 / Ctrl+Z / Ctrl+X", "Stop at the low / cost / midpoint"],
  ["Alt+1 / Alt+2", "Stop at the daily 10 / 20 EMA"],
  ["Ctrl+5 / Ctrl+6 / Ctrl+4", "Sell 33% / 50% / 70% and stop the rest at cost"],
  ["Ctrl+9", "Flatten the symbol"],
  ["Ctrl+Q", "Close every position"],
  ["Ctrl+C", "Cancel the symbol's orders"],
  ["F1 – F7", "Chart timeframes for the focused pane"],
  ["Insert / Num + / Num −", "Fit / zoom in / zoom out"],
  ["Page Down", "Line at the crosshair"],
  ["Enter / Esc", "Send / drop a confirm"],
];

export function KeysDialog(props: { open: boolean; onClose: () => void }) {
  return (
    <Dialog open={props.open} title="Keyboard" onClose={props.onClose}>
      <div className="help">
        {KEYS.map(([key, text]) => (
          <div key={key} style={{ display: "contents" }}>
            <kbd style={{ justifySelf: "start" }}>{key}</kbd>
            <span>{text}</span>
          </div>
        ))}
      </div>
      <p className="quiet">
        Chrome may keep Ctrl+1 – Ctrl+9 for switching tabs. If those keys do nothing, open the desk in its own window:
        <span className="mono"> chrome --app=http://127.0.0.1:5173</span>
      </p>
    </Dialog>
  );
}
