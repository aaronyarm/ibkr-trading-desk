import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { applyBook, applyTick } from "./apply";
import { BookPanel, type DockTab } from "./BookPanel";
import { ChartPane, SHORT, type Goto } from "./ChartPane";
import { ChartGuard } from "./ChartGuard";
import { DEFAULT_LAYOUT, LIMITS, clamp, loadLayout, normalizeLayout, saveLayout, useNarrow, usePhone, type Layout } from "./layout";
import { Watchlist } from "./Watchlist";
import { NewsPanel, type NewsFocus } from "./NewsPanel";
import { LogPanel } from "./LogPanel";
import { Splitter } from "./Splitter";
import { LayoutMenu } from "./LayoutMenu";
import { SymbolSearch } from "./SymbolSearch";
import { CheckFirstDialog, CloseAllDialog, KeysDialog, SettingsDialog } from "./Dialogs";
import { money, moneyIn, num, pct, px, signed, tone } from "./format";
import { BINDINGS, CHART_ONLY, CHART_PRESETS, IMMEDIATE, bindingFor, comboOf, keymap, lookup, typing } from "./keys";
import { AlertsPanel, chime } from "./AlertsPanel";
import { MacroButtons } from "./Macros";
import { SessionClock } from "./SessionClock";
import { PhoneStatus } from "./PhoneStatus";
import { Frozen } from "./Frozen";
import { setTheme, useTheme } from "./theme";
import { usePhoneViewport } from "./viewport";
import { expectChart, setChartTimingReport } from "./chartTiming";
import { perfRequested, runPerfCheck } from "./perf";
import { TradePanel, entryAction, loadEntry, saveEntry, type Entry, type StopBasis, type TrailConfig } from "./TradePanel";
import { BAR_SIZES, RANGES, type AuditEntry, type ChartMark, type Drawing, type NewsBrief, type PendingAction, type WorkingOrder, type DeskState, type Pane, type Events, type NewsDetail, type Pending, type Preview, type Quote } from "./types";

// A built page is served by the desk itself, so the API is on the page's own host (and https behind Tailscale serve).
// The Vite dev server is separate and talks to the desk on 8787.
const DESK = import.meta.env.VITE_DESK ?? (import.meta.env.DEV ? `${location.hostname}:8787` : location.host);
const SECURE = location.protocol === "https:";
const HTTP = `${SECURE ? "https" : "http"}://${DESK}`;
const WS = `${SECURE ? "wss" : "ws"}://${DESK}`;

// crypto.randomUUID exists only on https or localhost. The phone opens the desk over plain http on the tailnet.
function messageId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
const NO_BARS: Pane["bars"] = [];
// Stable empties for a chart pinned to another symbol, so its effects do not rerun every render.
const NO_ORDERS: WorkingOrder[] = [];
const NO_RANGE = { m1: null, m5: null };
const NO_NEWS: NewsBrief[] = [];
const NO_DRAWINGS: Drawing[] = [];
const NO_MARKS: ChartMark[] = [];
const TOAST_MS = 4000;
const ARM = new Set(["arm_trim", "arm_move"]);
const PREVIEW_MS = 1000;
type PhoneTab = "chart" | "trade" | "book" | "watch";
type Command = { id: number; type: "fit" | "in" | "out" | "hline" };
type Toast = { id: number; text: string; tone: "ok" | "error" | "warn" | "info" };
type Order = Record<string, unknown> & { type: "order" | "manual" | "modify" };

export function Desk(props: { popout?: string }) {
  const [state, setState] = useState<DeskState | null>(null);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [connected, setConnected] = useState(false);
  const [pending, setPending] = useState<Pending[]>([]);
  const [focused, setFocused] = useState("m");
  const [mobilePane, setMobilePane] = useState("m");
  // Stop / Disconnect while a live login waits on the phone: the first click only asks, the second cancels.
  const [stopAsked, setStopAsked] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!menuOpen) return;
    const close = (event: PointerEvent) => {
      if (!menuRef.current?.contains(event.target as Node)) setMenuOpen(false);
    };
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, [menuOpen]);
  useEffect(() => {
    if (!stopAsked) return;
    const timer = window.setTimeout(() => setStopAsked(false), 5000);
    return () => window.clearTimeout(timer);
  }, [stopAsked]);
  const [tab, setTab] = useState<PhoneTab>("chart");
  const [drawer, setDrawer] = useState(false);
  const [entry, setEntryState] = useState<Entry>(loadEntry);
  const [entryPreview, setEntryPreview] = useState<Preview | null>(null);
  const [armed, setArmed] = useState<"trim" | "move" | "trend" | "alert" | "avwap" | null>(null);
  const [command, setCommand] = useState<Command | null>(null);
  const [shares, setShares] = useState("100");
  const [price, setPrice] = useState("");
  const [side, setSide] = useState<"BUY" | "SELL">("BUY");
  const [orderType, setOrderType] = useState<"MKT" | "LMT" | "STP">("LMT");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [confirm, setConfirm] = useState<{ order: Order; label: string } | null>(null);
  // Connect picker: Live needs the word LIVE typed before Connect works.
  const [pickMode, setPickMode] = useState<"paper" | "live">("paper");
  const [liveWord, setLiveWord] = useState("");
  const [closeAll, setCloseAll] = useState(false);
  // An exit the desk wants checked in IBKR first: what to send again once the trader says so.
  const [askExit, setAskExit] = useState<{ payload: Record<string, unknown>; symbols: string[]; message: string } | null>(null);
  const sentPayload = useRef(new Map<string, Record<string, unknown>>());
  const askExitOpen = useRef(false);
  askExitOpen.current = askExit !== null;
  const [holdingsLater, setHoldingsLater] = useState(false);
  // The holdings on the card, as first shown: what the trader compares is what gets confirmed.
  const [shownHoldings, setShownHoldings] = useState<Record<string, number> | null>(null);
  const holdingsCheck = Boolean(state?.holdingsCheck);
  useEffect(() => setHoldingsLater(false), [holdingsCheck]);
  const holdingsOpen = holdingsCheck && !holdingsLater && Boolean(state?.ready);
  const heldNow = JSON.stringify(Object.fromEntries((state?.positions ?? []).map((item) => [item.symbol, item.qty] as const).sort((a, b) => a[0].localeCompare(b[0]))));
  useEffect(() => setShownHoldings(holdingsOpen ? JSON.parse(heldNow) : null), [holdingsOpen]);
  const holdingsMoved = shownHoldings !== null && JSON.stringify(shownHoldings) !== heldNow;
  const stopAlertCount = state?.stopAlerts?.length ?? 0;
  useEffect(() => {
    if (stopAlertCount) chime();
  }, [stopAlertCount]);
  // Real money shows in the tab name too, so a live window is never mistaken for paper.
  useEffect(() => {
    const base = document.title.replace(/^LIVE · /, "");
    document.title = state?.mode === "live" ? `LIVE · ${base}` : base;
  }, [state?.mode]);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [keysOpen, setKeysOpen] = useState(false);
  const [layout, setLayout] = useState<Layout>(loadLayout);
  const [events, setEvents] = useState<Events | null>(null);
  const [details, setDetails] = useState<Map<string, NewsDetail>>(() => new Map());
  const [dockTab, setDockTab] = useState<DockTab>("positions");
  const [newsFocus, setNewsFocus] = useState<NewsFocus>(null);
  const [goto, setGoto] = useState<Goto>(null);
  const [flash, setFlash] = useState<"up" | "down" | null>(null);
  const [audit, setAudit] = useState<AuditEntry[]>([]);
  const phone = usePhone();
  usePhoneViewport(phone);
  // A phone is always narrow, even held sideways.
  const narrow = useNarrow() || phone;
  // On a phone every panel lives behind a tab, so none can be closed away.
  const railOpen = layout.railOpen || phone;
  const dockOpen = layout.dockOpen || phone;
  // Below this width the watchlist opens as a drawer over the charts instead of a column.
  const tight = useNarrow(1180) && !phone;
  const watchColumn = phone || (layout.watchOpen && !tight);
  const savedKeys = state?.settings.hotkeys;
  const savedKeysKey = JSON.stringify(savedKeys ?? {});
  const keyTable = useMemo(() => lookup(keymap(savedKeys)), [savedKeysKey]); // eslint-disable-line react-hooks/exhaustive-deps
  const chartsRef = useRef<HTMLDivElement>(null);
  const asked = useRef(new Set<string>());
  const lastPrice = useRef<number | null>(null);
  const socket = useRef<WebSocket | null>(null);
  useEffect(() => {
    const report = (message: Record<string, unknown>) => {
      const ws = socket.current;
      if (!ws || ws.readyState !== WebSocket.OPEN) return false;
      ws.send(JSON.stringify(message));
      return true;
    };
    setChartTimingReport(report);
    // ?perf=1 measures this page once (main window only) and reports to /api/page-perf.
    if (perfRequested() && !props.popout) void runPerfCheck(report);
    return () => setChartTimingReport(null);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const shownSymbol = useRef("");
  const pendingRef = useRef<Pending[]>([]);
  // Called when the desk refuses a send, keyed by message id.
  const refused = useRef(new Map<string, () => void>());
  const sentAt = useRef(new Map<string, number>());
  const previewKey = useRef("");
  const entryKey = useRef("");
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
    setEntryPreview(null);
    setNewsFocus(null);
    setGoto(null);
    lastPrice.current = null;
  }

  useEffect(() => saveLayout(layout), [layout]);

  // Fetch the reasoning and links for stories on screen, once each.
  function requestDetails(ids: string[]) {
    const wanted = ids.filter((id) => !asked.current.has(id));
    if (!wanted.length) return;
    wanted.forEach((id) => asked.current.add(id));
    const ws = socket.current;
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "newsDetail", ids: wanted }));
  }

  useEffect(() => {
    let closed = false;
    let retry: number | undefined;
    const open = () => {
      const ws = new WebSocket(`${WS}/ws`);
      socket.current = ws;
      ws.onopen = () => {
        setConnected(true);
        const lost = pendingRef.current.length;
        if (lost) {
          notify(`${lost} order(s) not confirmed before the socket dropped. Not sent again. Check the book.`, "warn");
          setPending([]);
          sentPayload.current.clear();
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
        else if (message.type === "events") {
          if (message.symbol === shownSymbol.current || !shownSymbol.current) setEvents(message as Events);
        } else if (message.type === "audit") {
          const entry = message.entry as AuditEntry;
          setAudit((current) => [entry, ...current].slice(0, 1000));
          // A rejected order or a dropped Gateway must be heard, not only logged.
          if (entry.kind === "reject") {
            chime();
            notify(`Order rejected · ${entry.symbol} · ${entry.message}`, "error");
          } else if (entry.kind === "disconnect" && entry.message) {
            chime();
            notify(`Gateway: ${entry.message}`, "error");
          }
        } else if (message.type === "newsDetail") {
          setDetails((current) => {
            const next = new Map(current);
            for (const article of message.articles as NewsDetail[]) next.set(article.id, article);
            return next;
          });
        } else if (message.type === "preview") {
          const key = String(message.key ?? "");
          if (key.startsWith("entry:")) {
            // Any answer for the setup on screen counts, so the panel never flickers between asks.
            if (entryKey.current && key.startsWith(entryKey.current)) setEntryPreview(message as Preview);
          } else if (key === previewKey.current) setPreview(message as Preview);
        } else if (message.type === "ack") {
          setPending((items) => items.filter((item) => item.id !== message.id));
          const started = sentAt.current.get(message.id);
          sentAt.current.delete(message.id);
          const total = started === undefined ? "" : ` · total ${(performance.now() - started).toFixed(0)} ms`;
          const onRefused = refused.current.get(message.id);
          refused.current.delete(message.id);
          if (!message.ok) onRefused?.();
          const payload = sentPayload.current.get(message.id);
          sentPayload.current.delete(message.id);
          if (Array.isArray(message.check) && payload) {
            chime();
            // One question at a time: a second refused key is told, never swapped in under the button.
            if (askExitOpen.current) notify("Another exit key was not sent. Answer the open question first.", "warn");
            else setAskExit({ payload, symbols: message.check, message: message.message });
            return;
          }
          if (message.warning) notify(message.warning, "warn");
          if (typeof message.message === "string" && (message.message.startsWith("Alert:") || message.message.startsWith("Alert action"))) chime();
          if (!message.ok && message.message) notify(message.message, "error");
          else if (message.ok && message.message) {
            const took = typeof message.latencyUs === "number" ? ` · desk ${(message.latencyUs / 1000).toFixed(2)} ms${total}` : "";
            notify(message.message === "Sent" ? `Order sent${took}` : message.message, "ok");
          }
        }
      };
    };
    fetch(`${HTTP}/api/state`)
      .then((response) => response.json())
      .then((payload: DeskState) => takeSnapshot(payload))
      .catch(() => notify("The desk service is not running.", "error"));
    fetch(`${HTTP}/api/audit?limit=500`)
      .then((response) => response.json())
      .then((rows: AuditEntry[]) =>
        setAudit((current) => {
          const seen = new Set(current.map((entry) => entry.id));
          return [...current, ...rows.filter((entry) => !seen.has(entry.id))].sort((a, b) => b.id - a.id).slice(0, 1000);
        }),
      )
      .catch(() => {});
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
    expectCharts(payload);
    return true;
  }

  // Start the click-to-drawn clock on every pane this change reloads.
  function expectCharts(payload: Record<string, unknown>) {
    if (!state) return;
    if (payload.type === "symbol" && typeof payload.symbol === "string") {
      // Pinned panes keep their own symbol and do not reload.
      for (const pane of state.panes) if (!pane.link) expectChart(pane.id, payload.symbol, pane.barSize, pane.range);
    } else if (payload.type === "pane" && typeof payload.barSize === "string" && typeof payload.range === "string") {
      const pane = state.panes.find((item) => item.id === payload.paneId);
      if (!pane) return;
      const link = typeof payload.link === "string" ? payload.link : pane.link;
      expectChart(pane.id, link || state.symbol, payload.barSize, payload.range);
    }
  }

  function send(payload: Record<string, unknown>, label = "Sending", onRefused?: () => void) {
    const ws = socket.current;
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      notify("Desk socket is down. Nothing was sent.", "error");
      onRefused?.();
      return;
    }
    if (!state?.ready) {
      notify("Orders are off until the book syncs", "error");
      onRefused?.();
      return;
    }
    const id = messageId();
    if (onRefused) refused.current.set(id, onRefused);
    setPending((items) => [...items, { id, label }]);
    sentAt.current.set(id, performance.now());
    sentPayload.current.set(id, payload);
    // pressedAt lets the desk log the full key-press-to-IB time next to its own steps.
    ws.send(JSON.stringify({ ...payload, id, pressedAt: Date.now() }));
  }

  function requestPreview(order: Order, key: string) {
    previewKey.current = key;
    const { type, ...rest } = order;
    const ws = socket.current;
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ ...rest, type: "preview", kind: type, key }));
  }

  // The symbol on screen rides the order: if the desk moved to another symbol before the order is
  // handled (a second device, an alert), the desk refuses it instead of trading the other stock.
  function orderFor(action: string): Order {
    const order: Order = { type: "order", action, price: Number(price) || null, shares: Number(shares) || null };
    if (action !== "panic" && state?.symbol) order.symbol = state.symbol;
    return order;
  }

  // Every order goes through here. Confirm mode shows the plan first; exits never wait.
  // Live: every buy shows the confirm card, whatever the setting. The server refuses a live buy without it.
  function place(order: Order, label: string) {
    const action = String(order.action ?? "");
    const liveBuy = state?.mode === "live" && isBuy(order);
    if (liveBuy || (state?.settings.confirmOrders && !IMMEDIATE.has(action))) {
      askConfirm(order, label);
      return;
    }
    send(order);
  }

  function askConfirm(order: Order, label: string) {
    setConfirm({ order, label });
    setPreview(null);
    // The card sits in the Trade tab, which the phone hides while the chart is on screen.
    if (phone) setTab("trade");
    requestPreview(order, `confirm:${Date.now()}`);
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
    if (action === "panic") {
      // Button or hotkey: Close all only goes after the words are typed.
      setCloseAll(true);
      return;
    }
    const order = orderFor(action);
    if (!(state?.mode === "live" && isBuy(order)) && (!state?.settings.confirmOrders || IMMEDIATE.has(action))) closePreview();
    place(order, action);
  }

  function closePreview() {
    previewKey.current = "";
    setPreview(null);
  }

  function hover(action: string | null) {
    if (confirm) return;
    // A tap fires hover and focus but never the leave, so touch screens get no hover preview.
    if (action && (phone || !canHover())) return;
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

  function setEntry(next: Entry) {
    setEntryState(next);
    saveEntry(next);
    setEntryPreview(null);
  }

  // The entry panel shows the desk's own plan for the setup on screen, refreshed as prices move.
  // It runs the same planning code the order goes through, so the preview is what gets sent.
  const entryAct = entryAction(entry);
  const entrySymbol = state?.symbol ?? "";
  const entryReady = Boolean(state) && connected;
  const orhStopSetting = state?.settings.orhStop;
  const stopPctSetting = state?.settings.stopPct;
  useEffect(() => {
    if (!entryReady) return;
    let seq = 0;
    const prefix = `entry:${entrySymbol}:${entryAct}:`;
    entryKey.current = prefix;
    const ask = () => {
      if (document.hidden) return;
      const ws = socket.current;
      if (!ws || ws.readyState !== WebSocket.OPEN) return;
      ws.send(JSON.stringify({ type: "preview", kind: "order", action: entryAct, price: null, shares: null, key: `${prefix}${++seq}` }));
    };
    ask();
    const timer = window.setInterval(ask, PREVIEW_MS);
    return () => window.clearInterval(timer);
  }, [entryAct, entrySymbol, entryReady, orhStopSetting, stopPctSetting]);

  const macroArm = useRef<{ id: string; at: number } | null>(null);

  function runMacroMessage(payload: Record<string, unknown>) {
    const id = messageId();
    if (control({ ...payload, id })) sentPayload.current.set(id, payload);
  }

  // The desk plans it again from what is held now, so nothing old is sent.
  function sendChecked() {
    if (!askExit) return;
    const payload = { ...askExit.payload, checked: askExit.symbols };
    setAskExit(null);
    if (askExit.payload.type === "macro") runMacroMessage(payload);
    else send(payload);
  }

  function exitName(payload?: Record<string, unknown>) {
    if (!payload) return "";
    const button = state?.macros?.find((item) => item.id === payload.macroId);
    return `${button?.name ?? BINDINGS.find((item) => item.id === payload.action)?.label ?? "Sell order"} · ${payload.symbol ?? state?.symbol ?? ""}`;
  }

  function runMacro(id: string) {
    runMacroMessage({ type: "macro", op: "run", macroId: id, symbol: state?.symbol });
  }

  function sendConfirm() {
    if (!confirm) return;
    send({ ...confirm.order, confirmed: true });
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
    if (settingsOpen || keysOpen || askExit) return;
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
    // A custom button's own hotkey wins over the built-in map.
    const combo = !props.popout && !typing(event) ? comboOf(event) : null;
    const macro = combo ? (state?.macros ?? []).find((item) => item.key && item.key === combo) : undefined;
    if (macro) {
      event.preventDefault();
      // With "Confirm before sending" on, a button's hotkey has to be pressed twice within 3 s.
      const armedAt = macroArm.current;
      if (state?.settings.confirmOrders && !(armedAt && armedAt.id === macro.id && Date.now() - armedAt.at < 3000)) {
        macroArm.current = { id: macro.id, at: Date.now() };
        notify(`Press ${macro.key} again to run "${macro.name}": ${macro.lines.join(", ")}`, "warn");
        return;
      }
      macroArm.current = null;
      runMacro(macro.id);
      return;
    }
    const id = bindingFor(event, keyTable);
    if (!id) return;
    // A pop-out chart window never places orders from the keyboard.
    if (props.popout && !CHART_ONLY.has(id) && id !== "help") return;
    event.preventDefault();
    if (id === "help") setKeysOpen(true);
    else if (id === "news")
      setLayout((current) => {
        const now = current.newsMode[focused] ?? "off";
        return { ...current, newsMode: { ...current.newsMode, [focused]: now === "off" ? "all" : "off" } };
      });
    else if (id === "focus") {
      document.getElementById("position-card")?.focus();
      setTab("trade");
    } else if (id in CHART_PRESETS) {
      const [barSize, range] = CHART_PRESETS[id];
      control({ type: "pane", paneId: focused, barSize, range });
    } else if (id === "fit") setCommand({ id: Date.now(), type: "fit" });
    else if (id === "zoom_in") setCommand({ id: Date.now(), type: "in" });
    else if (id === "zoom_out") setCommand({ id: Date.now(), type: "out" });
    else if (id === "hline") setCommand({ id: Date.now(), type: "hline" });
    else if (id === "trend") {
      setArmed("trend");
      notify("Click two points on the chart. Esc drops it.");
    } else act(id);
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

  const lastQuote = state ? quotes.get(state.symbol)?.last : undefined;
  useEffect(() => {
    if (lastQuote == null) return;
    const before = lastPrice.current;
    lastPrice.current = lastQuote;
    if (before == null || before === lastQuote) return;
    setFlash(lastQuote > before ? "up" : "down");
    const timer = window.setTimeout(() => setFlash(null), 450);
    return () => window.clearTimeout(timer);
  }, [lastQuote]);

  const allOrders = state?.orders;
  const symbol = state?.symbol;
  const orders = useMemo(() => (allOrders ?? []).filter((order) => order.symbol === symbol), [allOrders, symbol]);

  if (!state) {
    return (
      <main className="boot">
        <div className="boot-card">
          <div className="brand">
            <span className="brand-mark" /> Desk
          </div>
          <div className="boot-bar" />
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
  const gatewayModes = state.gateway?.modes;
  const broker = state.mode === "paper" || state.mode === "live";
  const connecting = Boolean(state.gateway?.connecting);
  // A live login in flight: Connect waiting on the phone, or the desk reconnecting after a Gateway restart.
  const loginPending = state.gateway?.approvalSince != null || (state.mode === "live" && !state.ready);
  const stopGateway = () => {
    if (loginPending && !stopAsked) {
      setStopAsked(true);
      return;
    }
    setStopAsked(false);
    control({ type: "disconnect" });
  };
  const stopTitle = loginPending ? "IB is logging in. Stopping now cancels the login waiting on your phone, and IB will need a new approval." : undefined;
  const feed = state.health;
  const health = !connected || state.mode === "down" || (feed && !feed.ok) ? "bad" : state.ready ? "ok" : "warn";
  const statusText = !connected ? "Desk service offline" : state.message || state.note;
  const healthTitle = feed
    ? [
        feed.rttMs != null ? `IB round trip ${feed.rttMs} ms` : null,
        feed.quoteAge != null ? `quote ${feed.quoteAge.toFixed(1)} s old` : null,
        feed.ackMs != null ? `last IB ack ${feed.ackMs} ms (median ${feed.ackMedianMs} ms)` : null,
      ]
        .filter(Boolean)
        .join(" · ")
    : "";
  const news = events && events.symbol === state.symbol ? events.news : [];
  const newsStatus = events && events.symbol === state.symbol ? events.status : "";
  const paneIds = state.panes.map((pane) => pane.id);
  const single = paneIds.includes(layout.single) ? layout.single : paneIds[paneIds.length - 1];
  const shownPanes = narrow
    ? state.panes.filter((pane) => pane.id === mobilePane)
    : layout.charts === 1
      ? state.panes.filter((pane) => pane.id === single)
      : layout.charts === 2
        ? state.panes.slice(0, 2)
        : state.panes.slice(0, 4);
  const range = quote && quote.high > quote.low ? Math.min(100, Math.max(0, ((quote.last - quote.low) / (quote.high - quote.low)) * 100)) : null;

  function popOut(paneId: string) {
    const url = `${window.location.origin}${window.location.pathname}?popout=${encodeURIComponent(paneId)}`;
    const opened = window.open(url, `desk-chart-${paneId}`, "popup,width=1280,height=820");
    if (!opened) notify("The browser blocked the pop-out window. Allow pop-ups for the desk.", "warn");
  }

  function openNews(focus: NewsFocus) {
    setNewsFocus(focus);
    setDockTab("news");
    setLayout((current) => ({ ...current, dockOpen: true }));
    setTab("book");
  }

  // A row in the book (positions, orders, alerts) opens the trade panel on a phone, not the chart.
  function pickFromBook(next: string) {
    control({ type: "symbol", symbol: next });
    if (phone) setTab("trade");
  }

  function pickSymbol(next: string) {
    control({ type: "symbol", symbol: next });
    setDrawer(false);
    if (phone) setTab("chart");
  }

  const previewCard =
    confirm || preview ? (
      <PreviewCard preview={preview} live={state.mode === "live"} confirming={Boolean(confirm)} label={confirm?.label ?? preview?.action ?? ""} onSend={sendConfirm} onDrop={dropConfirm} onClose={closePreview} />
    ) : null;

  function chartView(pane: Pane, fitKey: string, maximized: boolean) {
    if (!state) return null;
    // A pinned chart shows another symbol: no orders, position, levels or lines of the desk's symbol on it.
    const target = pane.link || state.symbol;
    const own = target === state.symbol;
    return (
      <ChartGuard name={pane.id} key={pane.id}>
      <ChartPane
        paneId={pane.id}
        symbol={target}
        link={pane.link}
        onLink={(link) => control({ type: "pane", paneId: pane.id, barSize: pane.barSize, range: pane.range, link })}
        barSize={pane.barSize}
        range={pane.range}
        // Bars still from the previous symbol show as loading, never under the new name.
        bars={pane.symbol === target ? pane.bars : NO_BARS}
        error={pane.error}
        ext={pane.ext}
        fitKey={fitKey}
        orders={own ? orders : NO_ORDERS}
        avgCost={own ? position?.avgCost ?? null : null}
        openingRange={own ? state.openingRange : NO_RANGE}
        trailLevel={own && position && trail ? trail.level : null}
        news={own ? news : NO_NEWS}
        newsMode={layout.newsMode[pane.id] ?? "off"}
        details={details}
        focused={focused === pane.id}
        maximized={maximized}
        popout={Boolean(props.popout)}
        onPopOut={props.popout ? undefined : () => popOut(pane.id)}
        armed={focused === pane.id || armed !== "trend" ? armed : null}
        drawings={own ? state.drawings ?? [] : NO_DRAWINGS}
        onDrawing={(message) => control({ type: "drawing", ...message })}
        onArmTrend={() => {
          setFocused(pane.id);
          setArmed((current) => (current === "trend" ? null : "trend"));
        }}
        command={focused === pane.id ? command : null}
        goto={goto}
        barSizes={BAR_SIZES}
        ranges={RANGES}
        levels={state.levels ?? null}
        marks={own ? state.marks ?? NO_MARKS : state.paneMarks?.[target] ?? NO_MARKS}
        benchmark={state.benchmark ?? []}
        overlays={layout.overlays}
        onOverlays={(next) => setLayout((current) => ({ ...current, overlays: next }))}
        levelColors={layout.levelColors}
        onLevelColors={(next) => setLayout((current) => ({ ...current, levelColors: next }))}
        studies={layout.studies ?? {}}
        onStudies={(next) => setLayout((current) => ({ ...current, studies: next }))}
        alerts={state.alerts ?? []}
        extPrice={state.quotes.find((quote) => quote.symbol === target)?.last ?? null}
        onArmAvwap={() => {
          setFocused(pane.id);
          setArmed((current) => (current === "avwap" ? null : "avwap"));
        }}
        onArmAlert={() => {
          setFocused(pane.id);
          setArmed((current) => (current === "alert" ? null : "alert"));
        }}
        onAlertClick={(level) => {
          setArmed(null);
          const last = quote?.last ?? 0;
          control({ type: "alert", op: "add", symbol: state.symbol, kind: last && level < last ? "below" : "above", value: level });
          notify(`Alert set: ${state.symbol} ${last && level < last ? "at or under" : "at or over"} ${level}`, "ok");
        }}
        onAlertDelete={(id) => control({ type: "alert", op: "delete", alertId: id })}
        riskPerShare={own && position && position.stop != null && position.avgCost > position.stop ? position.avgCost - position.stop : null}
        onFocus={() => setFocused(pane.id)}
        onRange={(barSize, nextRange, ext) => control({ type: "pane", paneId: pane.id, barSize, range: nextRange, ...(ext === undefined ? {} : { ext }) })}
        onModify={(orderId, next, onRefused) => {
          setArmed(null);
          const order: Order = { type: "modify", orderId, price: next };
          const moved = state.orders.find((item) => item.id === orderId);
          // Live: a buy moved up (or a buy stop moved at all) needs the confirm card, as a new buy does.
          if (state.mode === "live" && moved?.side === "BUY" && !(moved.type === "LMT" && moved.limitPrice != null && next <= moved.limitPrice)) {
            askConfirm(order, `Move ${moved.symbol} buy to ${next}`);
            return;
          }
          send(order, "Sending", onRefused);
        }}
        onDisarm={() => setArmed(null)}
        onTrimClick={(next) => {
          setArmed(null);
          setPrice(String(next));
          place({ type: "order", action: "trim_at_click", price: next, shares: Number(shares) || null, symbol: state.symbol }, "Trim at click");
        }}
        onNewsMode={(mode) => setLayout((current) => ({ ...current, newsMode: { ...current.newsMode, [pane.id]: mode } }))}
        onMaximize={() =>
          setLayout((current) =>
            current.charts === 1 ? { ...current, charts: current.lastCharts ?? 2 } : { ...current, charts: 1, single: pane.id, lastCharts: current.charts },
          )
        }
        onNewsHover={requestDetails}
        onNewsOpen={(bucket, label) => openNews({ label, ids: bucket.items.map((item) => item.id) })}
      />
      </ChartGuard>
    );
  }

  // A pop-out window shows one chart and nothing else. It never places orders from the keyboard.
  if (props.popout) {
    const pane = state.panes.find((item) => item.id === props.popout) ?? state.panes[0];
    return (
      <main className="popout">
        <header className="popout-head">
          <span className={`dot ${health}`} title={statusText} />
          <strong>{state.symbol}</strong>
          <span className={`num last ${tone(quote?.change)}`}>{quote ? px(quote.last) : "—"}</span>
          <span className={`num ${tone(quote?.changePct)}`}>{quote ? pct(quote.changePct) : ""}</span>
          <span className="spacer" />
          <span className="faint">Pop-out · follows the desk&apos;s symbol · chart keys only</span>
        </header>
        {/* A buy dragged here on live still needs its confirm. */}
        <div className="popout-confirm">{previewCard}</div>
        <div className="popout-body">{chartView(pane, "popout", true)}</div>
        <Toasts items={toasts} />
        <CheckFirstDialog what={exitName(askExit?.payload)} message={askExit?.message ?? ""} onDrop={() => setAskExit(null)} onSend={sendChecked} />
      </main>
    );
  }

  const style = {
    "--rail": `${layout.rail}px`,
    "--dock": `${layout.dock}px`,
    "--watch": `${layout.watch}px`,
  } as React.CSSProperties;
  const keys = keymap(savedKeys);
  const account = state.account;
  const guard = state.guard;
  const fitKey = `${layout.charts}|${layout.dir}|${railOpen}|${dockOpen}|${watchColumn}|${shownPanes.length}`;
  const watchlist = (
    <Frozen paused={narrow && tab !== "watch" && !drawer}>
      {() => (
    <Watchlist
      state={state}
      quotes={quotes}
      onSymbol={pickSymbol}
      onWatch={(op, name, next) => control({ type: "watch", op, name, symbol: next })}
      onEpRefresh={() => control({ type: "epRefresh" })}
      onClose={drawer ? () => setDrawer(false) : undefined}
    />
      )}
    </Frozen>
  );

  return (
    <main
      className={`ws ${state.mode === "live" ? "live" : ""} ${railOpen ? "" : "no-rail"} ${dockOpen ? "" : "no-dock"} ${watchColumn ? "" : "no-watch"} ${phone ? "phone" : ""}`}
      data-tab={tab}
      style={style}
    >
      <header className="appbar">
        <div className="brand" aria-label="Desk">
          <span className="brand-mark" aria-hidden="true">
            <i />
            <i />
            <i />
          </span>
          desk
        </div>
        <span className={`mode ${state.mode}`} title={state.mode === "live" ? "Real money. Every buy asks for a confirm." : undefined}>
          {state.mode === "live" ? `LIVE · ${state.accountId}` : state.mode === "paper" ? "Paper" : state.mode === "down" ? "Offline" : "Demo"}
        </span>
        <SymbolSearch symbol={state.symbol} lists={state.lists} quotes={quotes} onPick={pickSymbol} />
        {guard?.locked ? (
          <span className="lock-pill" title={`${guard.reason}. Exits and stops still work.`}>
            <Icon path="M7 11V8a5 5 0 0 1 10 0v3M5 11h14v10H5z" />
            Entries locked
          </span>
        ) : null}
        {connected && feed && !feed.ok && broker ? (
          <span className="feed-pill" title={`${feed.reason}. New entries are refused until it recovers. Exits still work.`}>
            <Icon path="M12 9v4M12 17h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z" />
            {feed.reason} · entries blocked
          </span>
        ) : null}
        {holdingsCheck ? (
          <button className="lock-pill" onClick={() => setHoldingsLater(false)} title="Compare your holdings with IBKR. Exits still work.">
            Buys off · check holdings
          </button>
        ) : null}
        <SessionClock calendar={state.calendar ?? []} />
        {quote?.halted ? <span className="lock-pill halt" title="IB reports this symbol halted">{state.symbol} halted</span> : null}
        <div className="metrics">
          <Metric label="Day P&L" value={money(account.dayPnl)} extra={`${signed(account.dayR)}R`} tone={tone(account.dayPnl)} />
          <Metric label="Unrealized" value={money(account.unrealized)} tone={tone(account.unrealized)} className="hide-md" />
          <Metric label="Realized" value={money(account.realized)} tone={tone(account.realized)} className="hide-md" />
          <Metric label="Net liq" value={money(account.netLiq)} className="hide-sm" />
          <Metric label="Cash" value={money(account.cash)} tone={account.cash < 0 ? "down" : undefined} className="hide-sm" />
          <Metric label="Buying power" value={money(account.buyingPower)} className="hide-md" />
        </div>
        <span className={`dot ${health}`} title={healthTitle ? `${statusText} · ${healthTitle}` : statusText} />
        {!broker ? (
          <form
            className="connect"
            onSubmit={(event) => {
              event.preventDefault();
              if (pickMode === "live" && liveWord !== "LIVE") return;
              control({ type: "connect", mode: pickMode });
              setLiveWord("");
            }}
          >
            <div className="seg" role="radiogroup" aria-label="Account">
              <button type="button" role="radio" aria-checked={pickMode === "paper"} className={pickMode === "paper" ? "on" : ""} onClick={() => setPickMode("paper")}>
                Paper
              </button>
              <button
                type="button"
                role="radio"
                aria-checked={pickMode === "live"}
                className={pickMode === "live" ? "on live" : ""}
                disabled={!gatewayModes?.live.enabled}
                title={gatewayModes?.live.enabled ? `Real money: account ${gatewayModes.live.account ?? ""}` : gatewayModes?.live.reason || "Live trading is off."}
                onClick={() => setPickMode("live")}
              >
                Live
              </button>
            </div>
            {pickMode === "live" ? (
              <input
                className="live-word"
                value={liveWord}
                onChange={(event) => setLiveWord(event.target.value.toUpperCase())}
                placeholder="Type LIVE"
                aria-label="Type LIVE to connect to the real-money account"
                autoComplete="off"
                spellCheck={false}
              />
            ) : null}
            <button className={`btn primary ${pickMode === "live" ? "danger" : ""}`} type="submit" disabled={connecting || (pickMode === "live" && liveWord !== "LIVE")}>
              {connecting ? "Logging in…" : pickMode === "live" ? "Connect live" : "Connect"}
            </button>
            {connecting ? (
              <button type="button" className={`btn ghost ${stopAsked ? "danger" : ""}`} title={stopTitle} onClick={stopGateway}>
                {stopAsked ? "Cancel IB login?" : "Stop"}
              </button>
            ) : null}
          </form>
        ) : narrow ? null : (
          <button
            className={`btn ghost ${stopAsked ? "danger" : ""}`}
            title={stopTitle ?? (gatewayModes?.[state.mode === "live" ? "live" : "paper"]?.managed ? "Disconnect and stop Gateway. It stays logged out until you connect." : "Disconnect")}
            onClick={stopGateway}
          >
            {stopAsked ? "Cancel IB login?" : "Disconnect"}
          </button>
        )}
        {state.mode === "down" ? (
          <button className="btn ghost" onClick={() => control({ type: "demo" })}>
            Demo
          </button>
        ) : null}
        {narrow && broker ? (
          // Phone, connected: Settings and Disconnect share one menu so the bar stays one row.
          <div className="phone-menu" ref={menuRef}>
            <button className="icon-btn" aria-label="Menu" aria-expanded={menuOpen} onClick={() => setMenuOpen((open) => !open)}>
              <Icon path="M5 12h.01M12 12h.01M19 12h.01" />
            </button>
            {menuOpen ? (
              <div className="phone-menu-list" role="menu">
                <button
                  role="menuitem"
                  onClick={() => {
                    setMenuOpen(false);
                    setSettingsOpen(true);
                  }}
                >
                  Settings
                </button>
                <ThemeMenuItem onDone={() => setMenuOpen(false)} />
                <button
                  role="menuitem"
                  className={stopAsked ? "danger" : ""}
                  onClick={() => {
                    const asking = loginPending && !stopAsked;
                    stopGateway();
                    if (!asking) setMenuOpen(false);
                  }}
                >
                  {stopAsked ? "Cancel IB login? Tap again" : "Disconnect"}
                  {loginPending && !stopAsked ? <span className="faint">IB is logging in. This cancels it.</span> : null}
                </button>
              </div>
            ) : null}
          </div>
        ) : (
          <div className="app-tools">
            <ThemeButton />
            <button className="icon-btn" title={`Keyboard (${keys.help || "?"})`} aria-label="Keyboard shortcuts" onClick={() => setKeysOpen(true)}>
              <Icon path="M3 7h18v10H3zM6 10h1M9 10h1M12 10h1M15 10h1M18 10h0M7 14h10" />
            </button>
            <button className="icon-btn" title="Settings" aria-label="Settings" onClick={() => setSettingsOpen(true)}>
              <Icon path="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0M14 4v4M8 10v4M16 16v4" />
            </button>
          </div>
        )}
        {narrow ? (
          <PhoneStatus
            connected={connected}
            mode={state.mode}
            ready={ready}
            delayed={state.delayed}
            loginPending={loginPending}
            feed={feed}
            health={health}
            detail={healthTitle ? `${statusText} · ${healthTitle}` : statusText}
            calendar={state.calendar ?? []}
          />
        ) : null}
      </header>

      <div className="ws-body">
        {watchColumn ? (
          <>
            {watchlist}
            <Splitter
              dir="x"
              label="Resize watchlist"
              className="watch-splitter"
              onDrag={(delta) => setLayout((current) => ({ ...current, watch: clamp(current.watch + delta, LIMITS.watch) }))}
              onReset={() => setLayout((current) => ({ ...current, watch: DEFAULT_LAYOUT.watch }))}
            />
          </>
        ) : null}
        {drawer && !watchColumn ? (
          <div className="drawer" onClick={(event) => event.target === event.currentTarget && setDrawer(false)}>
            {watchlist}
          </div>
        ) : null}

        <section className="center">
          <div className="symbolbar">
            <button
              className={`icon-btn watch-toggle ${watchColumn || drawer ? "on" : ""}`}
              title="Watchlist"
              aria-label="Watchlist"
              onClick={() => (tight ? setDrawer((open) => !open) : setLayout((current) => ({ ...current, watchOpen: !current.watchOpen })))}
            >
              <Icon path="M4 5h16v14H4zM9 5v14" />
            </button>
            <div className="sym-id">
              <h1>{state.symbol}</h1>
              {position ? (
                <span className={position.qty < 0 ? "pill warn" : "pill long"}>
                  {position.qty < 0 ? `Short ${Math.abs(position.qty).toLocaleString("en-US")}` : `Long ${position.qty.toLocaleString("en-US")}`}
                </span>
              ) : null}
            </div>
            <div className="sym-price">
              <span key={`${quote?.last}`} className={`num last ${tone(quote?.change)} ${flash ? `flash-${flash}` : ""}`}>
                {quote ? px(quote.last) : "—"}
              </span>
              <span className={`num chg ${tone(quote?.change)}`}>{quote ? `${signed(quote.change)} (${pct(quote.changePct)})` : ""}</span>
            </div>
            <div className="sym-cell">
              <span>Bid / Ask</span>
              <b className="num">
                {quote ? px(quote.bid) : "—"} <span className="faint">/</span> {quote ? px(quote.ask) : "—"}
              </b>
            </div>
            <div className="sym-cell hide-md" title="Where the last sits in today's range">
              <span>Day range</span>
              <span className="range-bar">
                <span className="num">{quote ? px(quote.low) : "—"}</span>
                <span className="track">{range != null ? <i style={{ left: `${range}%` }} /> : null}</span>
                <span className="num">{quote ? px(quote.high) : "—"}</span>
              </span>
            </div>
            <div className="sym-cell hide-md">
              <span>RVOL</span>
              <b className="num">{num(quote?.rvol, 2, "×")}</b>
            </div>
            <div className="sym-cell hide-lg" title="Average daily range over 20 sessions: as a % and as average high minus low">
              <span>ADR</span>
              <b className="num">
                {num(state.daily.adr, 1, "%")}
                {state.daily.adrDollars != null ? <span className="faint"> · {moneyIn(state.daily.adrDollars, state.positions.find((row) => row.symbol === state.symbol)?.currency)}</span> : null}
              </b>
            </div>
            <span className="spacer" />
            <div className="layout-tools" role="group" aria-label="Layout">
              <button className={!narrow && layout.charts === 1 ? "on" : ""} onClick={() => setLayout((current) => ({ ...current, charts: 1, single: focused }))} title="One chart">
                <Icon path="M4 5h16v14H4z" />
              </button>
              <button className={!narrow && layout.charts === 2 && layout.dir === "row" ? "on" : ""} onClick={() => setLayout((current) => ({ ...current, charts: 2, dir: "row" }))} title="Two charts side by side">
                <Icon path="M4 5h16v14H4zM12 5v14" />
              </button>
              <button className={!narrow && layout.charts === 2 && layout.dir === "col" ? "on" : ""} onClick={() => setLayout((current) => ({ ...current, charts: 2, dir: "col" }))} title="Two charts stacked">
                <Icon path="M4 5h16v14H4zM4 12h16" />
              </button>
              <button className={!narrow && layout.charts === 4 ? "on" : ""} onClick={() => setLayout((current) => ({ ...current, charts: 4 }))} title="Four charts, 2 × 2. Each chart follows the desk or is pinned to a symbol.">
                <Icon path="M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z" />
              </button>
              <span className="tool-gap" />
              <LayoutMenu
                current={layout}
                panes={state.panes}
                onApply={(saved) => {
                  setLayout(normalizeLayout(saved.layout));
                  for (const pane of saved.panes) {
                    control({
                      type: "pane",
                      paneId: pane.id,
                      barSize: pane.barSize,
                      range: pane.range,
                      ext: pane.ext,
                      ...(pane.link === undefined ? {} : { link: pane.link }),
                    });
                  }
                  notify(`Layout "${saved.name}" applied`, "ok");
                }}
              />
              <span className="tool-gap" />
              <button className={layout.dockOpen ? "on" : ""} onClick={() => setLayout((current) => ({ ...current, dockOpen: !current.dockOpen }))} title="Positions and orders panel">
                <Icon path="M4 5h16v14H4zM4 14h16" />
              </button>
              <button className={layout.railOpen ? "on" : ""} onClick={() => setLayout((current) => ({ ...current, railOpen: !current.railOpen }))} title="Trade panel">
                <Icon path="M4 5h16v14H4zM15 5v14" />
              </button>
            </div>
          </div>

          <div className="chips">
            {state.panes.map((pane) => (
              <button
                key={pane.id}
                className={`${mobilePane === pane.id ? "on" : ""} ${pane.link ? "pinned" : ""}`}
                aria-label={`Show the ${pane.link || state.symbol} ${pane.barSize} chart${pane.link ? " (pinned)" : ""}`}
                onClick={() => {
                  setMobilePane(pane.id);
                  setFocused(pane.id);
                }}
              >
                {/* Each chip is a chart, named by symbol and timeframe; the timeframe itself changes in the chart's own header. */}
                {pane.link ? (
                  <svg className="pin" width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" aria-hidden="true">
                    <path d="M9 4h6l-1 6 4 4H6l4-4zM12 14v7" />
                  </svg>
                ) : null}
                {pane.link || state.symbol}
                <b>{SHORT[pane.barSize] ?? pane.barSize}</b>
              </button>
            ))}
          </div>

          <div className={`charts ${shownPanes.length > 2 ? "grid" : layout.dir}`} ref={chartsRef}>
            {shownPanes.map((pane, index) => {
              const first = index === 0 && shownPanes.length === 2;
              return (
                <Fragment key={pane.id}>
                  <div className="pane-slot" style={shownPanes.length > 2 ? undefined : first ? { flex: `0 0 ${layout.split * 100}%` } : { flex: "1 1 0" }}>
                    <Frozen paused={narrow && tab !== "chart"}>{() => chartView(pane, fitKey, shownPanes.length === 1 && !narrow)}</Frozen>
                  </div>
                  {first ? (
                    <Splitter
                      dir={layout.dir === "row" ? "x" : "y"}
                      label="Resize charts"
                      onDrag={(delta) => {
                        const box = chartsRef.current;
                        if (!box) return;
                        const size = layout.dir === "row" ? box.clientWidth : box.clientHeight;
                        setLayout((current) => ({ ...current, split: clamp(current.split + delta / size, LIMITS.split) }));
                      }}
                      onReset={() => setLayout((current) => ({ ...current, split: DEFAULT_LAYOUT.split }))}
                    />
                  ) : null}
                </Fragment>
              );
            })}
          </div>

          {phone ? (
            // The app bar's account metrics do not fit a phone; the Book tab carries them instead.
            <div className="phone-account" aria-label="Account summary">
              <Metric label="Net liq" value={money(account.netLiq)} />
              <Metric label="Day P&L" value={money(account.dayPnl)} extra={`${signed(account.dayR)}R`} tone={tone(account.dayPnl)} />
              <Metric label="Unrealized" value={money(account.unrealized)} tone={tone(account.unrealized)} />
              <Metric label="Realized" value={money(account.realized)} tone={tone(account.realized)} />
              <Metric label="Buying power" value={money(account.buyingPower)} />
              <Metric label="Cash" value={money(account.cash)} />
            </div>
          ) : null}
          {dockOpen ? (
            <>
              <Splitter
                dir="y"
                label="Resize the positions panel"
                className="dock-splitter"
                onDrag={(delta) => setLayout((current) => ({ ...current, dock: clamp(current.dock - delta, LIMITS.dock) }))}
                onReset={() => setLayout((current) => ({ ...current, dock: DEFAULT_LAYOUT.dock }))}
              />
              <Frozen paused={narrow && tab !== "book"}>
                {() => (
              <BookPanel
                state={state}
                onSymbol={pickFromBook}
                onFlatten={() => act("flatten")}
                onPanic={() => act("panic")}
                ready={ready}
                keys={keys}
                tab={dockTab}
                setTab={(next) => {
                  setDockTab(next);
                  if (next !== "news") setNewsFocus(null);
                }}
                newsCount={news.length}
                alertCount={(state.alerts ?? []).filter((alert) => alert.fired == null).length}
                alerts={
                  <AlertsPanel
                    alerts={state.alerts ?? []}
                    symbol={state.symbol}
                    epOrh={Boolean(state.epOrhAlerts)}
                    onAdd={(alert) => control({ type: "alert", op: "add", ...alert })}
                    macros={state.macros ?? []}
                    onDelete={(id) => control({ type: "alert", op: "delete", alertId: id })}
                    onClearFired={() => control({ type: "alert", op: "clear-fired" })}
                    onEpOrh={(on) => control({ type: "alert", op: "epOrh", on })}
                    onSymbol={pickSymbol}
                    telegram={state.telegram}
                    onTelegram={(off) => control({ type: "telegram", off })}
                  />
                }
                log={<LogPanel entries={audit} exportUrl={`${HTTP}/api/audit.csv`} onSymbol={pickSymbol} />}
                news={
                  <NewsPanel
                    symbol={state.symbol}
                    news={news}
                    status={newsStatus}
                    details={details}
                    focus={newsFocus}
                    onClearFocus={() => setNewsFocus(null)}
                    onGoto={(time) => {
                      setGoto({ id: Date.now(), time });
                      if (phone) setTab("chart");
                    }}
                    onNeedDetails={requestDetails}
                  />
                }
                onCancel={(orderId) => send({ type: "cancel", orderId })}
                onCancelAll={() => state.orders.forEach((order) => send({ type: "cancel", orderId: order.id }))}
              />
                )}
              </Frozen>
            </>
          ) : null}
        </section>

        {railOpen ? (
          <>
            <Splitter
              dir="x"
              label="Resize the trade panel"
              className="rail-splitter"
              onDrag={(delta) => setLayout((current) => ({ ...current, rail: clamp(current.rail - delta, LIMITS.rail) }))}
              onReset={() => setLayout((current) => ({ ...current, rail: DEFAULT_LAYOUT.rail }))}
            />
            <Frozen paused={narrow && tab !== "trade"}>
              {() => (
            <TradePanel
              buttons={
                <MacroButtons
                  macros={state.macros ?? []}
                  disabled={!ready}
                  confirm={Boolean(state.settings.confirmOrders)}
                  onRun={runMacro}
                  onSave={(macro) => control({ type: "macro", op: "save", macro })}
                  onDelete={(id) => control({ type: "macro", op: "delete", macroId: id })}
                />
              }
              symbol={state.symbol}
              quote={quote}
              position={position}
              orders={orders}
              daily={state.daily}
              openingRange={state.openingRange}
              trail={trail}
              rDollars={state.settings.rDollars}
              orhStop={state.settings.orhStop ?? "lod"}
              stopPct={state.settings.stopPct ?? 1}
              onStopPct={(value: number) => control({ type: "settings", values: { stopPct: value } })}
              confirmOrders={Boolean(state.settings.confirmOrders)}
              keys={keys}
              entry={entry}
              setEntry={setEntry}
              entryPreview={entryPreview}
              onEntry={() => act(entryAct)}
              armedEntries={state.armed ?? []}
              canArm={ready && (state.mode === "paper" || state.mode === "live")}
              live={state.mode === "live"}
              onArm={(minutes, size) =>
                control({ type: "arm", op: "add", symbol: state.symbol, minutes, size, ...(state.mode === "live" ? { confirmed: true } : {}) })
              }
              onDisarm={(id) => control({ type: "arm", op: "cancel", armId: id })}
              onArmClear={() => control({ type: "arm", op: "clear" })}
              onSymbol={(symbol) => control({ type: "symbol", symbol })}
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
                place({ type: "manual", side, qty: Number(shares), orderType, price: orderType === "MKT" ? null : Number(price) || null, symbol: state.symbol }, "Ticket")
              }
              onCancel={(orderId) => send({ type: "cancel", orderId })}
              tradeRiskR={state.portfolio?.riskR ?? null}
              onCore={(on: boolean) => control({ type: "core", symbol: state.symbol, on })}
              onTrail={(config: TrailConfig) => control({ type: "trail", symbol: state.symbol, ...config })}
              onOrhStop={(basis: StopBasis) => control({ type: "settings", values: { orhStop: basis } })}
              preview={previewCard}
              ready={ready}
              locked={guard?.locked ? guard.reason : ""}
            />
              )}
            </Frozen>
          </>
        ) : null}
      </div>

      <footer className="statusbar">
        <span className="status" title={healthTitle ? `${statusText} · ${healthTitle}` : statusText}>
          <span className={`dot ${health}`} />
          {statusText}
        </span>
        {feed?.rttMs != null ? <span className="hide-md">IB {feed.rttMs} ms</span> : null}
        {feed?.ackMedianMs != null ? <span className="hide-md">Order ack {feed.ackMedianMs} ms median</span> : null}
        <span className="spacer" />
        <span className="hide-md">Long only</span>
        {guard ? (
          <span className={`hide-md ${guard.locked ? "down" : ""}`} title="Entries lock for the day past either limit">
            Day {signed(guard.dayR)}R of −{guard.maxLossR}R · {guard.losers}/{guard.maxLosers} losers
          </span>
        ) : null}
        <button className="link" onClick={() => setKeysOpen(true)}>
          Shortcuts <kbd>{keys.help || "?"}</kbd>
        </button>
      </footer>

      <nav className="tabbar">
        {(["chart", "trade", "book", "watch"] as PhoneTab[]).map((item) => (
          <button key={item} className={tab === item ? "on" : ""} onClick={() => setTab(item)}>
            {item === "watch" ? "lists" : item}
          </button>
        ))}
      </nav>

      <CloseAllDialog
        open={closeAll}
        live={state?.mode === "live"}
        positions={state?.positions.length ?? 0}
        checks={state.exitChecks ?? {}}
        onClose={() => setCloseAll(false)}
        onConfirm={() => {
          closePreview();
          send({ ...orderFor("panic"), confirmed: true, checked: Object.keys(state.exitChecks ?? {}) }, "Close all");
        }}
      />
      <CheckFirstDialog what={exitName(askExit?.payload)} message={askExit?.message ?? ""} onDrop={() => setAskExit(null)} onSend={sendChecked} />
      {state.stopAlerts?.length ? (
        <div className="stop-alerts" role="alert">
          {state.stopAlerts.map((text) => (
            <div key={text}>{text}</div>
          ))}
        </div>
      ) : null}
      <SettingsDialog
        open={settingsOpen}
        settings={state.settings}
        live={state.mode === "live"}
        onClose={() => setSettingsOpen(false)}
        onSave={(values) => {
          if (control({ type: "settings", values })) {
            setSettingsOpen(false);
            notify("Settings saved", "ok");
          }
        }}
      />
      <KeysDialog
        open={keysOpen}
        saved={state.settings.hotkeys}
        onClose={() => setKeysOpen(false)}
        onSave={(map) => {
          if (control({ type: "settings", values: { hotkeys: map } })) {
            setKeysOpen(false);
            notify("Hotkeys saved", "ok");
          }
        }}
      />
      {holdingsCheck && !holdingsLater ? (
        <div className="reconcile" role="alertdialog" aria-label="Confirm your holdings">
          <div className="reconcile-head">
            <strong>Do these holdings match IBKR?</strong>
            <span className="faint">Buys are off until you confirm. Exits still work.</span>
          </div>
          <ul className="holdings">
            {Object.entries(shownHoldings ?? {}).map(([symbol, qty]) => (
              <li key={symbol} onClick={() => pickSymbol(symbol)}>
                <b>{symbol}</b> {qty} shares
              </li>
            ))}
            {shownHoldings && !Object.keys(shownHoldings).length ? <li>No shares held</li> : null}
          </ul>
          {state.reconcile ? (
            <ul className="holdings">
              {state.reconcile.items.map((item, index) => (
                <li key={index} className={item.kind}>
                  {item.text}
                </li>
              ))}
            </ul>
          ) : null}
          <div className="reconcile-foot">
            <button className="btn ghost" onClick={() => setHoldingsLater(true)}>
              Later
            </button>
            <button
              className="btn primary"
              disabled={!shownHoldings}
              onClick={() => {
                if (holdingsMoved) setShownHoldings(JSON.parse(heldNow));
                else control({ type: "holdingsOk", positions: shownHoldings });
              }}
            >
              {holdingsMoved ? "Holdings changed: show new list" : "They match IBKR"}
            </button>
          </div>
        </div>
      ) : state.reconcile ? (
        <div className="reconcile" role="alertdialog" aria-label="Changes while away">
          <div className="reconcile-head">
            <Icon path="M12 9v4M12 17h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z" />
            <strong>Account changed {state.reconcile.when}</strong>
            <span className="faint">{state.reconcile.account}</span>
          </div>
          <ul>
            {state.reconcile.items.slice(0, 8).map((item, index) => (
              <li key={index} className={item.kind} onClick={() => item.symbol && pickSymbol(item.symbol)}>
                {item.text}
              </li>
            ))}
          </ul>
          {state.reconcile.items.length > 8 ? <p className="quiet">and {state.reconcile.items.length - 8} more in the Log tab</p> : null}
          <div className="reconcile-foot">
            <button
              className="btn ghost"
              onClick={() => {
                setDockTab("orders");
                setLayout((current) => ({ ...current, dockOpen: true }));
                setTab("book");
              }}
            >
              Show orders
            </button>
            <button className="btn primary" onClick={() => control({ type: "reconcileAck" })}>
              Got it
            </button>
          </div>
        </div>
      ) : null}
      <Toasts items={toasts} />
      <PendingActions items={state.pendingActions ?? []} onAnswer={(alertId, send) => control({ type: "alertConfirm", alertId, send })} />
    </main>
  );
}

function Metric(props: { label: string; value: string; extra?: string; tone?: string; className?: string }) {
  return (
    <div className={`metric ${props.className ?? ""}`}>
      <span>{props.label}</span>
      <b className={`num ${props.tone ?? ""}`}>
        {props.value}
        {props.extra ? <small>{props.extra}</small> : null}
      </b>
    </div>
  );
}

function PreviewCard(props: {
  preview: Preview | null;
  live?: boolean;
  confirming: boolean;
  label: string;
  onSend: () => void;
  onDrop: () => void;
  onClose: () => void;
}) {
  const p = props.preview;
  const failed = p && !p.ok;
  return (
    <div className={`preview ${props.confirming ? "confirm" : ""} ${props.live ? "live" : ""} ${failed ? "error" : ""}`} role={props.confirming ? "alertdialog" : "status"}>
      <div className="section-head" style={{ margin: 0 }}>
        <span className="label">{props.confirming ? (props.live ? "Confirm LIVE order · real money" : "Confirm order") : "Preview"}</span>
        <span className="preview-tag">
          <span className="faint" style={{ fontSize: 11 }}>{props.label.replace(/_/g, " ")}</span>
          {props.confirming ? null : (
            <button className="x" onClick={props.onClose} aria-label="Close the preview" title="Close">
              ✕
            </button>
          )}
        </span>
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
              <span>{p.shares != null && p.shares < 0 ? "Of position" : p.pctCapital != null ? "Of capital" : "Of account"}</span>
              <b title={p.pctCapital != null ? `Of net liq: ${num(p.pctAccount, 1, "%")}` : undefined}>{num(p.pctCapital ?? p.pctAccount, 1, "%")}</b>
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

/** Alert actions waiting for an OK: one card each, with the time left. */
function PendingActions(props: { items: PendingAction[]; onAnswer: (alertId: number, send: boolean) => void }) {
  const [now, setNow] = useState(() => Date.now() / 1000);
  const count = props.items.length;
  useEffect(() => {
    if (!count) return;
    chime();
    const timer = window.setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => window.clearInterval(timer);
  }, [count]);
  if (!count) return null;
  return (
    <div className="pending-actions" role="alertdialog" aria-label="Alert actions waiting for your OK">
      {props.items.map((item) => (
        <div key={item.alertId} className="pending-card">
          <p>{item.text}</p>
          <div className="pending-row">
            <span className="faint">{Math.max(0, Math.round(item.expires - now))} s left</span>
            <button className="btn ghost" onClick={() => props.onAnswer(item.alertId, false)}>
              Drop
            </button>
            <button className="btn primary" onClick={() => props.onAnswer(item.alertId, true)}>
              Send
            </button>
          </div>
        </div>
      ))}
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

const SUN = "M12 3v2M12 19v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M3 12h2M19 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z";
const MOON = "M21 14.5A8.5 8.5 0 1 1 9.5 3a7 7 0 0 0 11.5 11.5z";

function ThemeButton() {
  const theme = useTheme();
  const light = theme === "light";
  return (
    <button
      className="icon-btn"
      title={light ? "Dark theme" : "Light theme"}
      aria-label={light ? "Switch to dark theme" : "Switch to light theme"}
      onClick={() => setTheme(light ? "dark" : "light")}
    >
      <Icon path={light ? MOON : SUN} />
    </button>
  );
}

function ThemeMenuItem(props: { onDone: () => void }) {
  const theme = useTheme();
  const light = theme === "light";
  return (
    <button
      role="menuitem"
      onClick={() => {
        setTheme(light ? "dark" : "light");
        props.onDone();
      }}
    >
      {light ? "Dark theme" : "Light theme"}
    </button>
  );
}

function Icon(props: { path: string }) {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
      <path d={props.path} />
    </svg>
  );
}

// Opens or adds to a long: the ones that need a confirm on live.
function isBuy(order: Order): boolean {
  if (order.type === "manual") return order.side === "BUY";
  return String(order.action ?? "").startsWith("buy");
}

function canHover(): boolean {
  try {
    return window.matchMedia("(hover: hover)").matches;
  } catch {
    return true;
  }
}
