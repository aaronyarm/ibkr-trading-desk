import { useEffect, useRef, useState, type ReactNode } from "react";
import { money } from "./format";
import { BINDINGS, BROWSER_KEYS, RESERVED, comboOf, keymap } from "./keys";
import type { Settings } from "./types";

function Dialog(props: { open: boolean; title: string; onClose: () => void; children: ReactNode; foot?: ReactNode; wide?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (props.open && !dialog.open) dialog.showModal();
    if (!props.open && dialog.open) dialog.close();
  }, [props.open]);
  return (
    <dialog
      ref={ref}
      className={props.wide ? "wide" : ""}
      onClose={props.onClose}
      onCancel={(event) => {
        event.preventDefault();
        props.onClose();
      }}
    >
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

/** Another exit or stop key too soon after the last: nothing was sent yet. */
export function CheckFirstDialog(props: { what: string; message: string; onDrop: () => void; onSend: () => void }) {
  return (
    <Dialog
      open={Boolean(props.message)}
      title="Check IBKR first"
      onClose={props.onDrop}
      foot={
        <>
          <button className="btn" onClick={props.onDrop}>
            Do not send
          </button>
          <button className="btn primary danger" onClick={props.onSend}>
            I checked IBKR, send it
          </button>
        </>
      }
    >
      <p>
        <b>{props.what}</b>
      </p>
      <p>{props.message}</p>
    </Dialog>
  );
}

/** Close all sells every position at market. It goes only after the trader types the words. */
export function CloseAllDialog(props: { open: boolean; live: boolean; positions: number; checks: Record<string, string>; onClose: () => void; onConfirm: () => void }) {
  const [words, setWords] = useState("");
  const ok = words.trim().toLowerCase() === "close all";
  useEffect(() => {
    if (props.open) setWords("");
  }, [props.open]);
  function submit() {
    if (!ok) return;
    props.onConfirm();
    props.onClose();
  }
  return (
    <Dialog
      open={props.open}
      title={props.live ? "Close all · LIVE" : "Close all"}
      onClose={props.onClose}
      foot={
        <>
          <button className="btn" onClick={props.onClose}>
            Keep positions
          </button>
          <button className="btn primary danger" disabled={!ok} onClick={submit}>
            Close all
          </button>
        </>
      }
    >
      <p>
        Cancels every working order, stops included, and sells all {props.positions} position{props.positions === 1 ? "" : "s"} at market
        {props.live ? ", with real money, long-term holdings included" : ""}.
      </p>
      {Object.keys(props.checks).length ? (
        <div className="lock-note">
          Check your shares and orders in IBKR first:
          {Object.entries(props.checks).map(([symbol, why]) => (
            <div key={symbol}>
              <b>{symbol}</b>: {why}
            </div>
          ))}
        </div>
      ) : null}
      <input
        className="live-word"
        autoFocus
        value={words}
        onChange={(event) => setWords(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter") submit();
        }}
        placeholder="Type Close all"
        aria-label="Type Close all to confirm"
        autoComplete="off"
        spellCheck={false}
      />
    </Dialog>
  );
}

export function SettingsDialog(props: {
  open: boolean;
  settings: Settings;
  // Connected to live: sizing and loss limits below are the live account's own.
  live?: boolean;
  onClose: () => void;
  onSave: (values: Settings) => void;
}) {
  const [draft, setDraft] = useState(() => toDraft(props.settings));
  useEffect(() => {
    if (props.open) setDraft(toDraft(props.settings));
  }, [props.open]); // eslint-disable-line react-hooks/exhaustive-deps

  const typed = Number(draft.tradingCapital) || 0;
  const live = props.settings.balance;
  const cash = Math.max(props.settings.cash ?? 0, 0);
  const capital = draft.capitalFromCash
    ? live > 0 ? Math.min(cash, live) : cash
    : typed > 0 ? (live > 0 ? Math.min(typed, live) : typed) : live;
  const pct = Number(draft.riskPct);
  const rValue = Number.isFinite(pct) ? (capital * pct) / 100 : 0;
  const capPct = Number(draft.maxPositionPct);
  const capValue = Number.isFinite(capPct) ? (capital * capPct) / 100 : 0;

  const field = (key: Exclude<keyof typeof draft, "confirmOrders" | "stopExt" | "capitalFromCash" | "armCancelOnLow">, label: string, hint: string, disabled = false) => (
    <label className="field">
      <span>{label}</span>
      <input
        className="num"
        inputMode="decimal"
        disabled={disabled}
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
                capitalFromCash: draft.capitalFromCash,
                riskPct: Number(draft.riskPct),
                maxPositionPct: Number(draft.maxPositionPct),
                maxShares: Number(draft.maxShares),
                maxNotional: Number(draft.maxNotional),
                maxLossR: Number(draft.maxLossR),
                maxLosers: Number(draft.maxLosers),
                staleSeconds: Number(draft.staleSeconds),
                repeatSeconds: Number(draft.repeatSeconds),
                armMaxStopPct: Number(draft.armMaxStopPct) || 0,
                armCancelAt: clockMinutes(draft.armCancelAt),
                armCancelOnLow: draft.armCancelOnLow ? 1 : 0,
                confirmOrders: draft.confirmOrders,
                stopExt: draft.stopExt,
              })
            }
          >
            Save
          </button>
        </>
      }
    >
      <div className="dialog-section first">
        {props.live ? (
          <p className="live-note">Live account. Risk, size caps and the kill switch here apply to real money only; paper keeps its own.</p>
        ) : null}
        <span className="label">Risk per trade</span>
        <div className="balance-row">
          <span>Account balance</span>
          <b className="num">{money(props.settings.balance)}</b>
          <small className="faint">{props.settings.balance ? "net liquidation, live" : ""}</small>
        </div>
        <div className="grid-3 fields">
          {draft.capitalFromCash
            ? field("tradingCapital", "Trading capital ($)", `Follows cash: ${money(cash)}`, true)
            : field("tradingCapital", "Trading capital ($)", "0 = the whole balance")}
          {field("riskPct", "Risk per trade (%)", "Of trading capital")}
          {field("maxPositionPct", "Max position (%)", "Of capital. 100 = no cap")}
        </div>
        <label className="toggle">
          <input
            type="checkbox"
            checked={draft.capitalFromCash}
            onChange={(event) => setDraft((current) => ({ ...current, capitalFromCash: event.target.checked }))}
          />
          <span>
            Trading capital = cash balance
            <small>
              Capital follows the account's free cash ({money(props.settings.cash ?? 0)} now) and updates as it changes, so 1R shrinks as
              cash is spent. No cash means no new entries.
            </small>
          </span>
        </label>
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
          {field("maxNotional", "Max order value", props.live ? "Live cap per buy order, in dollars" : "Per buy order, in dollars")}
        </div>
      </div>
      <div className="dialog-section">
        <span className="label">Entry checks</span>
        <div className="grid-2">
          {field("staleSeconds", "Max quote age, seconds", "Older quotes block entries, 4:00 to 20:00")}
          {field("repeatSeconds", "Double-press window, seconds", "Same buy again this soon is refused. 0 turns it off")}
        </div>
      </div>
      <div className="dialog-section">
        <span className="label">Armed opening-range entries</span>
        <p className="quiet">
          An armed entry is sent by the desk when the 1 or 5 minute range is set, with the stop read from that range. These apply to
          armed entries only.
        </p>
        <div className="grid-2">
          {field("armMaxStopPct", "Widest stop (%)", "Under the trigger. A wider range is skipped, and you are told. 0 = no limit")}
          {field("armCancelAt", "Cancel if unfilled at", "New York time, like 10:30. Empty or 0 = never")}
        </div>
        <label className="toggle">
          <input
            type="checkbox"
            checked={draft.armCancelOnLow}
            onChange={(event) => setDraft((current) => ({ ...current, armCancelOnLow: event.target.checked }))}
          />
          <span>
            Cancel when the range low breaks first
            <small>The setup failed if price loses the range low before it breaks the high. Checked once a second on the last price.</small>
          </span>
        </label>
      </div>
      <div className="dialog-section">
        <span className="label">Kill switch</span>
        <p className="quiet">Once a limit is hit, new entries stay off until tomorrow (New York time). Exits and stops always work.</p>
        <div className="grid-2">
          {field("maxLossR", "Max daily loss, in R", "0 turns it off")}
          {field("maxLosers", "Max losing trades", "Per day. 0 turns it off")}
        </div>
      </div>
      {/* It forces a layout: only while the dialog is open, never on every desk update. */}
      {props.open ? <p className="quiet viewport-info">{viewportInfo()}</p> : null}
      <div className="dialog-section">
        <span className="label">Stops trigger</span>
        <p className="quiet">
          Stops stay working until cancelled (GTC) either way. This only sets when a price can set them off. Applies to new stops and to the
          stops working now.
        </p>
        <div className="seg wide" role="radiogroup" aria-label="When stops can trigger">
          <button type="button" role="radio" aria-checked={!draft.stopExt} className={!draft.stopExt ? "on" : ""} onClick={() => setDraft((current) => ({ ...current, stopExt: false }))}>
            Regular hours only
          </button>
          <button type="button" role="radio" aria-checked={draft.stopExt} className={draft.stopExt ? "on" : ""} onClick={() => setDraft((current) => ({ ...current, stopExt: true }))}>
            Regular + extended (GTC+)
          </button>
        </div>
        <p className="quiet">
          {draft.stopExt
            ? "A thin pre- or post-market print through your stop can set it off."
            : "Pre- and post-market prints are ignored. A gap down at the open sells at the open, which can be below the stop."}
        </p>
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

/** "10:30" for 630 minutes after midnight; empty for 0 (never). */
export function clockText(minutes: number): string {
  if (!minutes || minutes <= 0) return "";
  return `${Math.floor(minutes / 60)}:${String(Math.round(minutes) % 60).padStart(2, "0")}`;
}

/** Minutes after midnight from "10:30", "1030" or "10". Anything unreadable is 0 (never). */
export function clockMinutes(text: string): number {
  const clean = text.trim();
  if (!clean) return 0;
  const match = /^(\d{1,2})(?::?(\d{2}))?$/.exec(clean);
  if (!match) return 0;
  const hours = Number(match[1]);
  const minutes = Number(match[2] ?? 0);
  if (hours > 23 || minutes > 59) return 0;
  return hours * 60 + minutes;
}

function toDraft(settings: Settings) {
  return {
    tradingCapital: String(settings.tradingCapital ?? 0),
    capitalFromCash: Boolean(settings.capitalFromCash),
    riskPct: String(settings.riskPct ?? 0.25),
    maxPositionPct: String(settings.maxPositionPct ?? 25),
    maxShares: String(settings.maxShares),
    maxNotional: String(settings.maxNotional),
    maxLossR: String(settings.maxLossR ?? 0),
    maxLosers: String(settings.maxLosers ?? 0),
    staleSeconds: String(settings.staleSeconds ?? 15),
    repeatSeconds: String(settings.repeatSeconds ?? 2),
    armMaxStopPct: String(settings.armMaxStopPct ?? 5),
    armCancelAt: clockText(settings.armCancelAt ?? 630),
    armCancelOnLow: (settings.armCancelOnLow ?? 1) !== 0,
    confirmOrders: settings.confirmOrders,
    stopExt: settings.stopExt ?? true,
  };
}

export function KeysDialog(props: {
  open: boolean;
  saved: Record<string, string> | undefined;
  onClose: () => void;
  onSave: (map: Record<string, string>) => void;
}) {
  const [draft, setDraft] = useState<Record<string, string>>(() => keymap(props.saved));
  const [listening, setListening] = useState<string | null>(null);
  const [note, setNote] = useState("");

  useEffect(() => {
    if (props.open) {
      setDraft(keymap(props.saved));
      setListening(null);
      setNote("");
    }
  }, [props.open]); // eslint-disable-line react-hooks/exhaustive-deps

  // While a row listens, the next key press becomes its combo.
  useEffect(() => {
    if (!listening) return;
    const onKey = (event: KeyboardEvent) => {
      event.preventDefault();
      event.stopPropagation();
      if (event.key === "Escape") {
        setListening(null);
        return;
      }
      if (event.key === "Backspace" || event.key === "Delete") {
        setDraft((current) => ({ ...current, [listening]: "" }));
        setListening(null);
        return;
      }
      const combo = comboOf(event);
      if (!combo) return;
      if (RESERVED.has(combo)) {
        setNote(`${combo} is kept by the desk (send, cancel a dialog, search).`);
        return;
      }
      const clash = Object.entries(draft).find(([id, value]) => value === combo && id !== listening);
      setDraft((current) => {
        const next = { ...current, [listening]: combo };
        if (clash) next[clash[0]] = "";
        return next;
      });
      setNote(clash ? `${combo} moved here from "${BINDINGS.find((item) => item.id === clash[0])?.label}", which is now unassigned.` : "");
      setListening(null);
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [listening, draft]);

  const groups = [...new Set(BINDINGS.map((item) => item.group))];
  const browserTaken = Object.values(draft).filter((combo) => BROWSER_KEYS.has(combo));

  return (
    <Dialog
      open={props.open}
      title="Hotkeys"
      wide
      onClose={() => (listening ? setListening(null) : props.onClose())}
      foot={
        <>
          <button className="btn ghost" onClick={() => setDraft(keymap({}))} title="Back to the DAS layout">
            Reset all
          </button>
          <span className="spacer" />
          <button className="btn ghost" onClick={props.onClose}>
            Cancel
          </button>
          <button className="btn primary" onClick={() => props.onSave(draft)}>
            Save
          </button>
        </>
      }
    >
      <p className="quiet" style={{ margin: 0 }}>
        Click a key, then press the new combination. Backspace clears it, Esc keeps the old one. Enter, Esc and / stay with the desk.
      </p>
      {note ? <p className="key-note">{note}</p> : null}
      <div className="key-grid">
        {groups.map((group) => (
          <section key={group}>
            <span className="label">{group}</span>
            {BINDINGS.filter((item) => item.group === group).map((item) => {
              const combo = draft[item.id];
              const taken = combo && BROWSER_KEYS.has(combo);
              return (
                <div key={item.id} className="key-row">
                  <span className="key-name" title={item.label}>{item.label}</span>
                  <button
                    className={`key-capture ${listening === item.id ? "listening" : ""} ${combo ? "" : "empty"} ${taken ? "warn" : ""}`}
                    onClick={() => setListening(listening === item.id ? null : item.id)}
                    title={taken ? "Chrome keeps this key in a normal tab. It works in an app window." : "Click, then press keys"}
                  >
                    {listening === item.id ? "Press keys…" : combo || "—"}
                  </button>
                  <button
                    className="key-reset"
                    disabled={combo === item.defaultKey}
                    onClick={() => setDraft((current) => ({ ...current, [item.id]: item.defaultKey }))}
                    title={item.defaultKey ? `Back to ${item.defaultKey}` : "Back to no key"}
                    aria-label={`Reset ${item.label}`}
                  >
                    ↺
                  </button>
                </div>
              );
            })}
          </section>
        ))}
      </div>
      {browserTaken.length ? (
        <p className="quiet">
          Chrome may keep {browserTaken.join(", ")} for itself in a normal tab. Open the desk as an app window to free them:
          <span className="mono"> chrome --app=http://127.0.0.1:5183</span>
        </p>
      ) : null}
    </Dialog>
  );
}

// Screen and window sizes, to diagnose layout gaps on a phone.
function viewportInfo(): string {
  const standalone = (navigator as Navigator & { standalone?: boolean }).standalone ? "home-screen app" : "browser";
  const probe = document.createElement("div");
  probe.style.cssText = "position:fixed;padding:env(safe-area-inset-top) 0 env(safe-area-inset-bottom);visibility:hidden";
  document.body.appendChild(probe);
  const style = getComputedStyle(probe);
  const safe = `${parseFloat(style.paddingTop)}/${parseFloat(style.paddingBottom)}`;
  probe.remove();
  const visual = window.visualViewport;
  const shell = document.querySelector(".ws")?.getBoundingClientRect();
  return `Mobile 2 · Screen ${screen.width}×${screen.height} · window ${window.innerWidth}×${window.innerHeight} · visual ${visual?.height.toFixed(0) ?? "—"} · desk ${shell?.height.toFixed(0) ?? "—"} · safe ${safe} · ${standalone}`;
}
