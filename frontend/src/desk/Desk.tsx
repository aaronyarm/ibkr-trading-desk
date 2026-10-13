import { useEffect, useMemo, useRef, useState } from "react";
import { applyBook, applyTick } from "./apply";
import { BottomDock } from "./BottomDock";
import { ChartPane } from "./ChartPane";
import { KeysDialog, SettingsDialog } from "./Dialogs";
import { money, num, pct, px, signed, tone } from "./format";
import { IMMEDIATE, actionFor, chartFor } from "./keys";
import { PositionCard, type TrailConfig } from "./PositionCard";
import { BAR_SIZES, RANGES, type DeskState, type Pending, type Preview, type Quote } from "./types";

const DESK = import.meta.env.VITE_DESK ?? "127.0.0.1:8787";
const TOAST_MS = 4000;
const ARM = new Set(["arm_trim", "arm_move"]);
type Command = { id: number; type: "fit" | "in" | "out" | "hline" };
type Toast = { id: number; text: string; tone: "ok" | "error" | "warn" | "info" };
type Order = Record<string, unknown> & { type: "order" | "manual" };

export function Desk() {
  const [state, setState] = useState<DeskState | null>(null);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [connected, setConnected] = useState(false);
  const [pending, setPending] = useState<Pending[]>([]);
  const [focused, setFocused] = useState("m");
  const [mobilePane, setMobilePane] = useState("m");
  const [tab, setTab] = useState("chart");
  const [armed, setArmed] = useState<"trim" | "move" | null>(null);
  const [command, setCommand] = useState<Command | null>(null);
  const [shares, setShares] = useState("100");
  const [price, setPrice] = useState("");
  const [side, setSide] = useState<"BUY" | "SELL">("BUY");
  const [orderType, setOrderType] = useState<"MKT" | "LMT" | "STP">("LMT");
  const [port, setPort] = useState("4002");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [confirm, setConfirm] = useState<{ order: Order; label: string } | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [keysOpen, setKeysOpen] = useState(false);
  const socket = useRef<WebSocket | null>(null);
  const shownSymbol = useRef("");
  const pendingRef = useRef<Pending[]>([]);
  const previewKey = useRef("");
  const toastId = useRef(0);
  const onKeyRef = useRef<(event: KeyboardEvent) => void>(() => {});
  pendingRef.current = pending;

  function notify(text: string, toneName: Toast["tone"] = "info") {
    const id = ++toastId.current;
    setToasts((items) => [...items.slice(-3), { id, text, tone: toneName }]);
    window.setTimeout(() => setToasts((items) => items.filter((item) => item.id !== id)), TOAST_MS);
  }

  // Seed the price box with the last only when the symbol changes, so a snapshot
  // never overwrites a price the trader typed.
  function takeSnapshot(next: DeskState) {
    setState(next);
    if (next.symbol === shownSymbol.current) return;
    shownSymbol.current = next.symbol;
    const quote = next.quotes?.find((item) => item.symbol === next.symbol);
    setPrice(quote && quote.last > 0 ? String(quote.last) : "");
    setConfirm(null);
    setPreview(null);
  }

  useEffect(() => {
    let closed = false;
    let retry: number | undefined;
    const open = () => {
      const ws = new WebSocket(`ws://${DESK}/ws`);
      socket.current = ws;
      ws.onopen = () => {
        setConnected(true);
        const lost = pendingRef.current.length;
        if (lost) {
          notify(`${lost} order(s) not confirmed before the socket dropped. Not sent again. Check the book.`, "warn");
          setPending([]);
        }
      };
      ws.onclose = () => {
        setConnected(false);
        if (!closed) retry = window.setTimeout(open, 1000);
      };
      ws.onmessage = (event) => {
        let message;
        try {
          message = JSON.parse(event.data);
        } catch {
          return;
        }
        if (message.type === "snapshot") takeSnapshot(message as DeskState);
        else if (message.type === "tick") setState((current) => (current ? applyTick(current, message) : current));
        else if (message.type === "book") setState((current) => (current ? applyBook(current, message) : current));
        else if (message.type === "preview") {
          if (message.key === previewKey.current) setPreview(message as Preview);
        } else if (message.type === "ack") {
          setPending((items) => items.filter((item) => item.id !== message.id));
          if (!message.ok && message.message) notify(message.message, "error");
          else if (message.ok && message.message) notify(message.message === "Sent" ? "Order sent" : message.message, "ok");
        }
      };
    };
    fetch(`http://${DESK}/api/state`)
      .then((response) => response.json())
      .then((payload: DeskState) => takeSnapshot(payload))
      .catch(() => notify("The desk service is not running.", "error"));
    open();
    return () => {
      closed = true;
      if (retry) window.clearTimeout(retry);
      socket.current?.close();
    };
  }, []);

  function control(payload: Record<string, unknown>): boolean {
    const ws = socket.current;
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      notify("Desk socket is down. Nothing was sent.", "error");
      return false;
    }
    ws.send(JSON.stringify(payload));
    return true;
  }

  function send(payload: Record<string, unknown>, label = "Sending") {
    const ws = socket.current;
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      notify("Desk socket is down. Nothing was sent.", "error");
      return;
    }
    if (!state?.ready) {
      notify("Orders are off until the book syncs", "error");
      return;
    }
    const id = crypto.randomUUID();
    setPending((items) => [...items, { id, label }]);
    ws.send(JSON.stringify({ ...payload, id }));
  }

  function requestPreview(order: Order, key: string) {
    previewKey.current = key;
    const { type, ...rest } = order;
    const ws = socket.current;
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ ...rest, type: "preview", kind: type, key }));
  }

  function orderFor(action: string): Order {
    return { type: "order", action, price: Number(price) || null, shares: Number(shares) || null };
  }

  // Every order goes through here. Confirm mode shows the plan first; exits never wait.
  function place(order: Order, label: string) {
    const action = String(order.action ?? "");
    if (state?.settings.confirmOrders && !IMMEDIATE.has(action)) {
      setConfirm({ order, label });
      setPreview(null);
      requestPreview(order, `confirm:${Date.now()}`);
      return;
    }
    send(order);
  }

  function act(action: string) {
    if (action === "arm_trim") {
      setArmed("trim");
      notify("Click a price on the chart. Esc drops it.");
      return;
    }
    if (action === "arm_move") {
      setArmed("move");
      notify("Drag the stop on the chart. Esc drops it.");
      return;
    }
    place(orderFor(action), action);
  }

  function hover(action: string | null) {
    if (confirm) return;
    if (!action || ARM.has(action)) {
      previewKey.current = "";
      setPreview(null);
      return;
    }
    requestPreview(orderFor(action), `hover:${action}:${Date.now()}`);
  }

  // Prices move while a confirm waits. Keep its numbers live.
  useEffect(() => {
    if (!confirm) return;
    const timer = window.setInterval(() => requestPreview(confirm.order, previewKey.current), 1000);
    return () => window.clearInterval(timer);
  }, [confirm]); // eslint-disable-line react-hooks/exhaustive-deps

  function sendConfirm() {
    if (!confirm) return;
    send(confirm.order);
    setConfirm(null);
    setPreview(null);
    previewKey.current = "";
  }

  function dropConfirm() {
    setConfirm(null);
    setPreview(null);
    previewKey.current = "";
  }

  onKeyRef.current = (event: KeyboardEvent) => {
    if (settingsOpen || keysOpen) return;
    if (confirm && event.key === "Enter") {
      event.preventDefault();
      sendConfirm();
      return;
    }
    if (event.key === "Escape" && (confirm || armed)) {
      dropConfirm();
      setArmed(null);
      return;
    }
    if (event.key === "?" && !(event.target instanceof HTMLInputElement)) {
      setKeysOpen(true);
      return;
    }
    const chart = chartFor(event);
    if (chart) {
      event.preventDefault();
      if (chart === "focus") {
        document.getElementById("position-card")?.focus();
        setTab("position");
        return;
      }
      if (typeof chart === "object") {
        control({ type: "pane", paneId: focused, barSize: chart.barSize, range: chart.range });
        return;
      }
      setCommand({ id: Date.now(), type: chart });
      return;
    }
    const action = actionFor(event);
    if (!action) return;
    event.preventDefault();
    act(action);
  };

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => onKeyRef.current(event);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const quotes = useMemo(() => {
    const map = new Map<string, Quote>();
    state?.quotes.forEach((quote) => map.set(quote.symbol, quote));
    return map;
  }, [state?.quotes]);

  const allOrders = state?.orders;
  const symbol = state?.symbol;
  const orders = useMemo(() => (allOrders ?? []).filter((order) => order.symbol === symbol), [allOrders, symbol]);

  if (!state) {
    return (
      <main className="boot">
        <div style={{ display: "grid", gap: 8, justifyItems: "center" }}>
          <div className="brand">
            <span className="brand-mark" /> Desk
          </div>
          <span>Opening the desk…</span>
        </div>
        <Toasts items={toasts} />
      </main>
    );
  }

  const quote = quotes.get(state.symbol);
  const position = state.positions.find((item) => item.symbol === state.symbol);
  const trail = state.trails?.[state.symbol];
  const ready = state.ready && connected;
  const health = !connected || state.mode === "down" ? "bad" : state.ready ? "ok" : "warn";
  const statusText = !connected ? "Desk service offline" : state.message || state.note;

  const previewCard =
    confirm || preview ? (
      <PreviewCard
        preview={preview}
        confirming={Boolean(confirm)}
        label={confirm?.label ?? preview?.action ?? ""}
        onSend={sendConfirm}
        onDrop={dropConfirm}
      />
    ) : null;

  return (
    <main className="desk" data-tab={tab} data-mobile-pane={mobilePane}>
      <header className="top">
        <div className="brand">
          <span className="brand-mark" />
          Desk
        </div>
        <span className={`mode ${state.mode}`}>{state.mode === "paper" ? "Paper" : state.mode === "down" ? "Offline" : "Demo"}</span>
        <form
          className="symbol-box"
          onSubmit={(event) => {
            event.preventDefault();
            const next = String(new FormData(event.currentTarget).get("symbol") ?? "").trim();
            if (next) control({ type: "symbol", symbol: next });
            (document.activeElement as HTMLElement | null)?.blur();
          }}
        >
          <input name="symbol" aria-label="Symbol" defaultValue={state.symbol} key={state.symbol} autoComplete="off" spellCheck={false} />
        </form>
        <div className="quote-strip">
          <span className={`last ${tone(quote?.change)}`}>{quote ? px(quote.last) : "—"}</span>
          <span className={`num ${tone(quote?.changePct)}`}>{quote ? pct(quote.changePct) : ""}</span>
          <span className="cell">
            <span>Bid</span>
            <span className="num up">{quote ? px(quote.bid) : "—"}</span>
          </span>
          <span className="cell">
            <span>Ask</span>
            <span className="num down">{quote ? px(quote.ask) : "—"}</span>
          </span>
          <span className="cell hide-md">
            <span>Range</span>
            <span className="num">{quote ? `${px(quote.low)} – ${px(quote.high)}` : "—"}</span>
          </span>
          <span className="cell hide-md">
            <span>RVOL</span>
            <span className="num">{num(quote?.rvol, 2, "×")}</span>
          </span>
          <span className="cell">
            <span>Day</span>
            <span className={`num ${tone(state.account.dayPnl)}`}>
              {money(state.account.dayPnl)} · {signed(state.account.dayR)}R
            </span>
          </span>
        </div>
        <span className="spacer" />
        <span className="status" title={statusText}>
          <span className={`dot ${health}`} />
          {statusText}
        </span>
        {state.mode !== "paper" ? (
          <form
            className="connect"
            onSubmit={(event) => {
              event.preventDefault();
              control({ type: "connect", host: "127.0.0.1", port: Number(port), clientId: 1 });
            }}
          >
            <input className="num" aria-label="Paper port" inputMode="numeric" value={port} onChange={(event) => setPort(event.target.value)} />
            <button className="btn primary" type="submit">
              Connect paper
            </button>
          </form>
        ) : (
          <button className="btn ghost" onClick={() => control({ type: "disconnect" })}>
            Disconnect
          </button>
        )}
        {state.mode === "down" ? (
          <button className="btn ghost" onClick={() => control({ type: "demo" })}>
            Demo
          </button>
        ) : null}
        <button className="icon-btn" title="Keyboard (?)" aria-label="Keyboard shortcuts" onClick={() => setKeysOpen(true)}>
          <Icon path="M3 7h18v10H3zM6 10h1M9 10h1M12 10h1M15 10h1M18 10h0M7 14h10" />
        </button>
        <button className="icon-btn" title="Settings" aria-label="Settings" onClick={() => setSettingsOpen(true)}>
          <Icon path="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0M14 4v4M8 10v4M16 16v4" />
        </button>
      </header>

      <div className="chips">
        {state.panes.map((pane) => (
          <button
            key={pane.id}
            className={mobilePane === pane.id ? "on" : ""}
            onClick={() => {
              setMobilePane(pane.id);
              setFocused(pane.id);
            }}
          >
            {pane.barSize}
          </button>
        ))}
      </div>

      <div className="main">
        <div className="charts">
          {state.panes.map((pane) => (
            <ChartPane
              key={pane.id}
              paneId={pane.id}
              symbol={state.symbol}
              barSize={pane.barSize}
              range={pane.range}
              bars={pane.bars}
              error={pane.error}
              orders={orders}
              avgCost={position?.avgCost ?? null}
              openingRange={state.openingRange}
              trailLevel={position && trail ? trail.level : null}
              focused={focused === pane.id}
              armed={armed}
              command={focused === pane.id ? command : null}
              barSizes={BAR_SIZES}
              ranges={RANGES}
              onFocus={() => setFocused(pane.id)}
              onRange={(barSize, range) => control({ type: "pane", paneId: pane.id, barSize, range })}
              onModify={(orderId, next) => {
                setArmed(null);
                send({ type: "modify", orderId, price: next });
              }}
              onDisarm={() => setArmed(null)}
              onTrimClick={(next) => {
                setArmed(null);
                setPrice(String(next));
                place({ type: "order", action: "trim_at_click", price: next, shares: Number(shares) || null }, "Trim at click");
              }}
            />
          ))}
        </div>
        <PositionCard
          symbol={state.symbol}
          quote={quote}
          position={position}
          orders={orders}
          daily={state.daily}
          openingRange={state.openingRange}
          trail={trail}
          rDollars={state.settings.rDollars}
          shares={shares}
          price={price}
          side={side}
          orderType={orderType}
          setShares={setShares}
          setPrice={setPrice}
          setSide={setSide}
          setOrderType={setOrderType}
          onAction={act}
          onHover={hover}
          onManual={() =>
            place(
              { type: "manual", side, qty: Number(shares), orderType, price: orderType === "MKT" ? null : Number(price) || null },
              "Ticket",
            )
          }
          onCancel={(orderId) => send({ type: "cancel", orderId })}
          onTrail={(config: TrailConfig) => control({ type: "trail", symbol: state.symbol, ...config })}
          preview={previewCard}
          ready={ready}
        />
      </div>

      <BottomDock
        state={state}
        quotes={quotes}
        onSymbol={(next) => control({ type: "symbol", symbol: next })}
        onWatch={(op, name, next) => control({ type: "watch", op, name, symbol: next })}
        onFlatten={() => act("flatten")}
        onPanic={() => act("panic")}
        ready={ready}
      />

      <nav className="tabbar">
        {["chart", "position", "book", "account"].map((item) => (
          <button key={item} className={tab === item ? "on" : ""} onClick={() => setTab(item)}>
            {item}
          </button>
        ))}
      </nav>

      <SettingsDialog
        open={settingsOpen}
        settings={state.settings}
        onClose={() => setSettingsOpen(false)}
        onSave={(values) => {
          if (control({ type: "settings", values })) {
            setSettingsOpen(false);
            notify("Settings saved", "ok");
          }
        }}
      />
      <KeysDialog open={keysOpen} onClose={() => setKeysOpen(false)} />
      <Toasts items={toasts} />
    </main>
  );
}

function PreviewCard(props: {
  preview: Preview | null;
  confirming: boolean;
  label: string;
  onSend: () => void;
  onDrop: () => void;
}) {
  const p = props.preview;
  const failed = p && !p.ok;
  return (
    <div className={`preview ${props.confirming ? "confirm" : ""} ${failed ? "error" : ""}`} role={props.confirming ? "alertdialog" : "status"}>
      <div className="section-head" style={{ margin: 0 }}>
        <span className="label">{props.confirming ? "Confirm order" : "Preview"}</span>
        <span className="faint" style={{ fontSize: 11 }}>{props.label.replace(/_/g, " ")}</span>
      </div>
      {!p ? <p className="quiet">Planning…</p> : null}
      {failed ? <p className="quiet" style={{ color: "var(--down)" }}>{p.message}</p> : null}
      {p && p.ok ? (
        <>
          <ul>
            {(p.lines ?? []).map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          <div className="metrics">
            <div>
              <span>Shares</span>
              <b>{p.shares == null ? "—" : p.shares.toLocaleString("en-US")}</b>
            </div>
            <div>
              <span>Value</span>
              <b>{money(p.notional)}</b>
            </div>
            <div>
              <span>{p.shares != null && p.shares < 0 ? "Of position" : "Of account"}</span>
              <b>{num(p.pctAccount, 1, "%")}</b>
            </div>
            <div>
              <span>Risk</span>
              <b>{money(p.risk)}</b>
            </div>
            <div>
              <span>R</span>
              <b>{num(p.riskR, 2, "R")}</b>
            </div>
            <div>
              <span>Stop / ADR</span>
              <b className={p.stopAdr != null && p.stopAdr > 1 ? "down" : ""}>{num(p.stopAdr, 2, "×")}</b>
            </div>
          </div>
        </>
      ) : null}
      {props.confirming ? (
        <div className="actions">
          <button className="btn ghost" onClick={props.onDrop}>
            Drop <kbd>Esc</kbd>
          </button>
          <button className="btn primary" onClick={props.onSend} disabled={!p || !p.ok}>
            Send <kbd>Enter</kbd>
          </button>
        </div>
      ) : null}
    </div>
  );
}

function Toasts(props: { items: Toast[] }) {
  return (
    <div className="toasts" aria-live="polite">
      {props.items.map((item) => (
        <div key={item.id} className={`toast ${item.tone}`}>
          {item.text}
        </div>
      ))}
    </div>
  );
}

function Icon(props: { path: string }) {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
      <path d={props.path} />
    </svg>
  );
}
