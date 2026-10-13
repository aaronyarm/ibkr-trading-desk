import { useEffect, useMemo, useRef, useState } from "react";
import { applyBook, applyTick } from "./apply";
import { BottomDock } from "./BottomDock";
import { ChartPane } from "./ChartPane";
import { money, pct, px, tone } from "./format";
import { actionFor, chartFor } from "./keys";
import { PositionCard } from "./PositionCard";
import { BAR_SIZES, RANGES, type DeskState, type Pending, type Quote } from "./types";

const DESK = import.meta.env.VITE_DESK ?? "127.0.0.1:8787";
const NOTICE_MS = 4000;
type Command = { id: number; type: "fit" | "in" | "out" | "hline" };

export function Desk() {
  const [state, setState] = useState<DeskState | null>(null);
  const [notice, setNotice] = useState("");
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
  const socket = useRef<WebSocket | null>(null);
  const shownSymbol = useRef("");
  const pendingRef = useRef<Pending[]>([]);
  pendingRef.current = pending;
  const onKeyRef = useRef<(event: KeyboardEvent) => void>(() => {});

  // Seed the price box with the last only when the symbol changes, so a snapshot
  // never overwrites a price the trader typed.
  function takeSnapshot(next: DeskState) {
    setState(next);
    if (next.symbol === shownSymbol.current) return;
    shownSymbol.current = next.symbol;
    const quote = next.quotes?.find((item) => item.symbol === next.symbol);
    setPrice(quote && quote.last > 0 ? String(quote.last) : "");
  }

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(""), NOTICE_MS);
    return () => window.clearTimeout(timer);
  }, [notice]);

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
          setNotice(`${lost} order(s) not confirmed before the socket dropped. Not sent again. Check the book.`);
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
        if (message.type === "snapshot") {
          takeSnapshot(message as DeskState);
          return;
        }
        if (message.type === "tick") {
          setState((current) => (current ? applyTick(current, message) : current));
          return;
        }
        if (message.type === "book") {
          setState((current) => (current ? applyBook(current, message) : current));
          return;
        }
        if (message.type === "ack") {
          setPending((items) => items.filter((item) => item.id !== message.id));
          if (message.message) setNotice(message.message);
        }
      };
    };
    fetch(`http://${DESK}/api/state`)
      .then((response) => response.json())
      .then((payload: DeskState) => takeSnapshot(payload))
      .catch(() => setNotice("The desk service is not running."));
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
      setNotice("Desk socket is down. Nothing was sent.");
      return false;
    }
    ws.send(JSON.stringify(payload));
    return true;
  }

  function send(payload: Record<string, unknown>, label: string) {
    const ws = socket.current;
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      setNotice("Desk socket is down. Nothing was sent.");
      return;
    }
    if (!state?.ready) {
      setNotice("Orders are off until the book syncs");
      return;
    }
    const id = crypto.randomUUID();
    setPending((items) => [...items, { id, label }]);
    ws.send(JSON.stringify({ ...payload, id }));
  }

  function act(action: string) {
    if (action === "arm_trim") {
      setArmed("trim");
      setNotice("Click a price on the chart.");
      return;
    }
    if (action === "arm_move") {
      setArmed("move");
      setNotice("Drag the stop on the chart.");
      return;
    }
    send({ type: "order", action, price: Number(price) || null, shares: Number(shares) || null }, "Sending");
  }

  onKeyRef.current = (event: KeyboardEvent) => {
    if (event.key === "Escape" && armed) {
      setArmed(null);
      setNotice("");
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
  const orders = useMemo(
    () => (allOrders ?? []).filter((order) => order.symbol === symbol),
    [allOrders, symbol],
  );

  if (!state) {
    return <main className="boot">{notice || "Opening the desk…"}</main>;
  }

  const quote = quotes.get(state.symbol);
  const position = state.positions.find((item) => item.symbol === state.symbol);
  const badge = state.mode === "paper" ? "Paper" : state.mode === "down" ? "Off" : "Demo";
  const ready = state.ready && connected;

  return (
    <main className="desk" data-tab={tab} data-mobile-pane={mobilePane}>
      <header className="top">
        <span className={`badge ${state.mode}`}>{badge}</span>
        <form
          onSubmit={(event) => {
            event.preventDefault();
            const next = String(new FormData(event.currentTarget).get("symbol") ?? "").trim();
            if (next) control({ type: "symbol", symbol: next });
          }}
        >
          <input name="symbol" aria-label="Symbol" defaultValue={state.symbol} key={state.symbol} autoComplete="off" />
        </form>
        <strong className="last">{quote ? px(quote.last) : "—"}</strong>
        <span className="up">{quote ? px(quote.bid) : ""}</span>
        <span className="down">{quote ? px(quote.ask) : ""}</span>
        <span className={tone(quote?.changePct)}>{quote ? pct(quote.changePct) : ""}</span>
        <span className={tone(state.account.dayPnl)}>
          {money(state.account.dayPnl)} {state.account.dayR.toFixed(2)}R
        </span>
        <span className="link-state">{connected ? state.note : "Desk socket down"}</span>
        {state.mode !== "paper" ? (
          <form
            className="connect"
            onSubmit={(event) => {
              event.preventDefault();
              control({ type: "connect", host: "127.0.0.1", port: Number(port), clientId: 1 });
            }}
          >
            <input aria-label="Paper port" inputMode="numeric" value={port} onChange={(event) => setPort(event.target.value)} />
            <button type="submit">Connect paper</button>
          </form>
        ) : (
          <button className="text" onClick={() => control({ type: "disconnect" })}>
            Disconnect
          </button>
        )}
        {state.mode === "down" ? (
          <button className="text" onClick={() => control({ type: "demo" })}>
            Use demo book
          </button>
        ) : null}
        {notice || state.message ? <span className="notice">{notice || state.message}</span> : null}
        {pending[0] ? <span className="notice">{pending[0].label}</span> : null}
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
              focused={focused === pane.id}
              armed={armed}
              command={focused === pane.id ? command : null}
              barSizes={BAR_SIZES}
              ranges={RANGES}
              onFocus={() => setFocused(pane.id)}
              onRange={(barSize, range) => control({ type: "pane", paneId: pane.id, barSize, range })}
              onModify={(orderId, next) => {
                setArmed(null);
                send({ type: "modify", orderId, price: next }, "Sending");
              }}
              onDisarm={() => setArmed(null)}
              onTrimClick={(next) => {
                setArmed(null);
                setPrice(String(next));
                send({ type: "order", action: "trim_at_click", price: next, shares: Number(shares) || null }, "Sending");
              }}
            />
          ))}
        </div>
        <PositionCard
          symbol={state.symbol}
          quote={quote}
          position={position}
          orders={orders}
          shares={shares}
          price={price}
          side={side}
          orderType={orderType}
          setShares={setShares}
          setPrice={setPrice}
          setSide={setSide}
          setOrderType={setOrderType}
          onAction={act}
          onManual={() =>
            send(
              {
                type: "manual",
                side,
                qty: Number(shares),
                orderType,
                price: orderType === "MKT" ? null : Number(price) || null,
              },
              "Sending",
            )
          }
          onCancel={(orderId) => send({ type: "cancel", orderId }, "Sending")}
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
    </main>
  );
}
