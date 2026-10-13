import { useEffect, useMemo, useRef, useState } from "react";
import { applyBook, applyTick } from "./apply";
import { BottomDock } from "./BottomDock";
import { ChartPane } from "./ChartPane";
import { money, pct, px, tone } from "./format";
import { actionFor, chartFor } from "./keys";
import { PositionCard } from "./PositionCard";
import { BAR_SIZES, RANGES, type DeskState, type Quote } from "./types";

const DESK = "127.0.0.1:8787";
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
  const [holdPanic, setHoldPanic] = useState(false);
  const socket = useRef<WebSocket | null>(null);
  const seen = useRef(new Set<string>());

  useEffect(() => {
    let closed = false;
    let retry: number | undefined;
    const open = () => {
      const ws = new WebSocket(`ws://${DESK}/ws`);
      socket.current = ws;
      ws.onopen = () => {
        setConnected(true);
        setPending((items) =>
          items.map((item) => ({ ...item, label: "Not confirmed. Not sent again." })),
        );
      };
      ws.onclose = () => {
        setConnected(false);
        if (!closed) retry = window.setTimeout(open, 1000);
      };
      ws.onmessage = (event) => {
        const message = JSON.parse(event.data);
        if (message.type === "snapshot") {
          const next = message as DeskState;
          setState(next);
          const quote = next.quotes.find((item) => item.symbol === next.symbol);
          if (quote) setPrice(String(quote.last));
          return;
        }
        if (message.type === "tick") {
          setState((current) => (current ? applyTick(current, message) : current));
          return;
        }
        if (message.type === "book") {
          setState((current) => (current ? applyBook(current, message) : message));
          return;
        }
        if (message.type === "ack") {
          setPending((items) => items.filter((item) => item.id !== message.id));
          if (message.message) setNotice(message.message);
          if (!message.ok && message.message) setNotice(message.message);
        }
      };
    };
    fetch(`http://${DESK}/api/state`)
      .then((response) => response.json())
      .then((payload) => {
        setState(payload);
        const quote = payload.quotes?.find((item: Quote) => item.symbol === payload.symbol);
        if (quote) setPrice(String(quote.last));
      })
      .catch(() => setNotice("The desk service is not running."));
    open();
    return () => {
      closed = true;
      if (retry) window.clearTimeout(retry);
      socket.current?.close();
    };
  }, []);

  function send(payload: Record<string, unknown>, label: string) {
    const ws = socket.current;
    if (!ws || ws.readyState !== WebSocket.OPEN || !state?.ready) {
      setNotice(state?.ready ? "Desk socket is down. Nothing was sent." : "Orders are off until the book syncs");
      return;
    }
    const id = crypto.randomUUID();
    if (seen.current.has(id)) return;
    seen.current.add(id);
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

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const chart = chartFor(event);
      if (chart) {
        event.preventDefault();
        if (chart === "focus") {
          document.getElementById("position-card")?.focus();
          setTab("position");
          return;
        }
        if (typeof chart === "object") {
          const ws = socket.current;
          if (ws && ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ type: "pane", paneId: focused, barSize: chart.barSize, range: chart.range }));
          }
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
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const quotes = useMemo(() => {
    const map = new Map<string, Quote>();
    state?.quotes.forEach((quote) => map.set(quote.symbol, quote));
    return map;
  }, [state?.quotes]);

  if (!state) {
    return <main className="boot">{notice || "Opening the desk…"}</main>;
  }

  const quote = quotes.get(state.symbol);
  const position = state.positions.find((item) => item.symbol === state.symbol);
  const orders = state.orders.filter((order) => order.symbol === state.symbol);
  const badge = state.mode === "paper" ? "Paper" : state.mode === "down" ? "Off" : "Demo";

  return (
    <main className="desk" data-tab={tab} data-mobile-pane={mobilePane}>
      <header className="top">
        <span className={`badge ${state.mode}`}>{badge}</span>
        <form
          onSubmit={(event) => {
            event.preventDefault();
            const symbol = new FormData(event.currentTarget).get("symbol");
            socket.current?.send(JSON.stringify({ type: "symbol", symbol }));
          }}
        >
          <input name="symbol" aria-label="Symbol" defaultValue={state.symbol} key={state.symbol} />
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
              socket.current?.send(JSON.stringify({ type: "connect", host: "127.0.0.1", port: Number(port), clientId: 1 }));
            }}
          >
            <input aria-label="Paper port" value={port} onChange={(event) => setPort(event.target.value)} />
            <button type="submit">Connect paper</button>
          </form>
        ) : (
          <button
            className="text"
            onClick={() => socket.current?.send(JSON.stringify({ type: "disconnect" }))}
          >
            Disconnect
          </button>
        )}
        {state.mode === "down" ? (
          <button className="text" onClick={() => socket.current?.send(JSON.stringify({ type: "demo" }))}>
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
              onRange={(barSize, range) =>
                socket.current?.send(JSON.stringify({ type: "pane", paneId: pane.id, barSize, range }))
              }
              onModify={(orderId, next) => {
                setArmed(null);
                send({ type: "modify", orderId, price: next }, "Sending");
              }}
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
                price: orderType === "MKT" ? null : Number(price),
              },
              "Sending",
            )
          }
          onCancel={(orderId) => send({ type: "cancel", orderId }, "Sending")}
          ready={state.ready && connected}
        />
      </div>

      <BottomDock
        state={state}
        quotes={quotes}
        onSymbol={(symbol) => socket.current?.send(JSON.stringify({ type: "symbol", symbol }))}
        onWatch={(op, name, symbol) =>
          socket.current?.send(JSON.stringify({ type: "watch", op, name, symbol }))
        }
        onFlatten={() => act("flatten")}
        onPanic={() => {
          setHoldPanic(false);
          act("panic");
        }}
        ready={state.ready && connected}
        holdPanic={holdPanic}
        setHoldPanic={setHoldPanic}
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
