import { useEffect, useMemo, useRef, useState } from "react";
import { FitList } from "./fit";
import type { DeskState, Quote } from "./types";
import { pct, px, tone } from "./format";
import { COLUMNS, heatColor, loadPrefs, savePrefs, type ColumnKey, type HeatKey, type WatchPrefs } from "./watchColumns";

type SortKey = "symbol" | ColumnKey;

const NEW_LIST = "__new__";
// Markets feeds the market strip; Main is where the desk lands. Both can be cleared, never deleted.
const PROTECTED = new Set(["Markets", "Main"]);
const ARM_MS = 3000;
// Row height grows by one line for every 3 metrics after the first 3.
const ROW_BASE = 46;
const LINE = 14;
const PER_LINE = 3;
const BY_KEY = new Map(COLUMNS.map((column) => [column.key, column]));
const HEATS: { key: HeatKey; label: string }[] = [
  { key: "change", label: "Today's change" },
  { key: "rvol", label: "Relative volume" },
  { key: "off", label: "Off" },
];

type Props = {
  state: DeskState;
  quotes: Map<string, Quote>;
  onSymbol: (symbol: string) => void;
  onWatch: (op: string, name: string, symbol?: string) => void;
  onEpRefresh: () => void;
  onClose?: () => void;
};

/** The left column: one list at a time, the active symbol highlighted, market context at the foot. */
export function Watchlist(props: Props) {
  const [listName, setListName] = useState("Main");
  const [adding, setAdding] = useState("");
  const [sort, setSort] = useState<{ key: SortKey; dir: 1 | -1 }>({ key: "symbol", dir: 1 });
  const [prefs, setPrefs] = useState<WatchPrefs>(loadPrefs);
  useEffect(() => savePrefs(prefs), [prefs]);
  const metaCols = prefs.cols.filter((key) => key !== "changePct");
  const metaLines: ColumnKey[][] = [];
  for (let index = 0; index < metaCols.length; index += PER_LINE) metaLines.push(metaCols.slice(index, index + PER_LINE));
  const rowHeight = ROW_BASE + Math.max(0, metaLines.length - 1) * LINE;
  const sorts: { key: SortKey; label: string; title: string }[] = [
    { key: "symbol", label: "A–Z", title: "Sort by symbol" },
    { key: "changePct", label: "Chg", title: "Sort by today's change" },
    ...metaCols.map((key) => ({ key, label: BY_KEY.get(key)!.label, title: `Sort by ${BY_KEY.get(key)!.title.toLowerCase()}` })),
  ];
  const lists = Object.keys(props.state.lists).filter((name) => name !== "Markets");
  const shownList = lists.includes(listName) ? listName : lists[0] ?? "Main";
  const markets = props.state.lists.Markets ?? [];
  // Clear and Delete take two clicks: the first arms the button for 3 s.
  const [armed, setArmed] = useState<"" | "clear" | "delete">("");
  useEffect(() => {
    if (!armed) return;
    const timer = window.setTimeout(() => setArmed(""), ARM_MS);
    return () => window.clearTimeout(timer);
  }, [armed]);
  useEffect(() => setArmed(""), [shownList]);

  function act(kind: "clear" | "delete") {
    if (armed !== kind) {
      setArmed(kind);
      return;
    }
    setArmed("");
    if (kind === "clear") props.onWatch("clear", shownList);
    else {
      props.onWatch("delete-list", shownList);
      setListName("Main");
    }
  }

  const openBySymbol = useMemo(() => {
    const map = new Map<string, number>();
    for (const order of props.state.orders) map.set(order.symbol, (map.get(order.symbol) ?? 0) + 1);
    return map;
  }, [props.state.orders]);
  const held = useMemo(() => new Set(props.state.positions.map((item) => item.symbol)), [props.state.positions]);

  const rows = useMemo(() => {
    const items = (props.state.lists[shownList] ?? []).map((symbol) => ({ symbol, quote: props.quotes.get(symbol) }));
    const value = (row: (typeof items)[number]) => (sort.key === "symbol" ? row.symbol : BY_KEY.get(sort.key)?.value(row.quote) ?? null);
    return items.sort((a, b) => {
      const left = value(a);
      const right = value(b);
      if (left == null) return 1;
      if (right == null) return -1;
      return (left < right ? -1 : left > right ? 1 : 0) * sort.dir;
    });
  }, [props.state.lists, shownList, props.quotes, sort]);

  function pickSort(key: SortKey) {
    setSort((current) => ({
      key,
      dir: current.key === key ? (current.dir === 1 ? -1 : 1) : key === "symbol" ? 1 : -1,
    }));
  }

  return (
    <aside className="watch" aria-label="Watchlist">
      <div className="watch-head">
        <select
          aria-label="Watchlist"
          value={shownList}
          onChange={(event) => {
            if (event.target.value !== NEW_LIST) {
              setListName(event.target.value);
              return;
            }
            const name = window.prompt("Name the new list")?.trim();
            if (!name) return;
            props.onWatch("add-list", name);
            setListName(name);
          }}
        >
          {lists.map((name) => (
            <option key={name}>{name}</option>
          ))}
          <option value={NEW_LIST}>New list…</option>
        </select>
        <ColumnMenu prefs={prefs} onChange={setPrefs} />
        <span className="watch-count">{rows.length}</span>
        {props.onClose ? (
          <button className="icon-btn sm" aria-label="Close watchlist" onClick={props.onClose}>
            ✕
          </button>
        ) : null}
      </div>
      <form
        className="watch-add"
        onSubmit={(event) => {
          event.preventDefault();
          const symbol = adding.trim().toUpperCase();
          if (!symbol) return;
          props.onWatch("add", shownList, symbol);
          setAdding("");
        }}
      >
        <input aria-label={`Add a symbol to ${shownList}`} placeholder={`Add to ${shownList}`} value={adding} spellCheck={false} onChange={(event) => setAdding(event.target.value.toUpperCase())} />
      </form>
      <div className="watch-actions">
        {props.state.epFeed?.enabled && shownList === props.state.epFeed.list ? (
          <button
            disabled={props.state.epFeed.refreshing}
            title="Ask EP Desk to rescan and add any new passing gappers"
            onClick={props.onEpRefresh}
          >
            {props.state.epFeed.refreshing ? "Refreshing…" : "Refresh"}
          </button>
        ) : null}
        <button
          className={armed === "clear" ? "armed" : ""}
          disabled={!rows.length}
          title={armed === "clear" ? "Click again to clear" : `Remove every symbol from ${shownList}`}
          onClick={() => act("clear")}
        >
          {armed === "clear" ? `Clear ${rows.length}?` : "Clear"}
        </button>
        <button
          className={armed === "delete" ? "armed" : ""}
          disabled={PROTECTED.has(shownList)}
          title={PROTECTED.has(shownList) ? `${shownList} can be cleared, not deleted` : `Delete the ${shownList} list`}
          onClick={() => act("delete")}
        >
          {armed === "delete" ? "Delete?" : "Delete"}
        </button>
      </div>
      <div className="watch-sort" role="group" aria-label="Sort the list">
        {sorts.map((item) => (
          <button key={item.key} title={item.title} className={sort.key === item.key ? "on" : ""} onClick={() => pickSort(item.key)}>
            {item.label}
            {sort.key === item.key ? (sort.dir === 1 ? " ↑" : " ↓") : ""}
          </button>
        ))}
      </div>
      <FitList items={rows} rowHeight={rowHeight} resetKey={shownList} className="watch-rows" empty={<p className="empty">Empty list. Add a symbol above.</p>}>
        {(visible) => (
          <ul className="watch-list">
            {visible.map(({ symbol, quote }) => {
              const live = quote && quote.last > 0;
              const orders = openBySymbol.get(symbol);
              return (
                <li key={symbol} className={symbol === props.state.symbol ? "active" : ""} style={{ ["--heat" as string]: heatColor(quote, prefs.heat), ["--row-h" as string]: `${rowHeight}px` }}>
                  <button className="watch-row" onClick={() => props.onSymbol(symbol)}>
                    <span className="watch-sym">
                      <b>{symbol}</b>
                      {held.has(symbol) ? <i className="mark held" title="Open position" /> : null}
                      {orders ? <i className="mark orders" title={`${orders} working ${orders === 1 ? "order" : "orders"}`} /> : null}
                      {quote?.halted ? <span className="halt-tag" title="IB reports this symbol halted">HALT</span> : null}
                    </span>
                    <span className="num watch-last">{live ? px(quote.last) : "—"}</span>
                    <span className="watch-meta" title={metaCols.map((key) => `${BY_KEY.get(key)!.title}: ${BY_KEY.get(key)!.show(quote)}`).join("\n")}>
                      {metaLines.map((line, lineIndex) => (
                        <span key={lineIndex} className="watch-meta-line">
                          {line.map((key, index) => (
                            <span key={key} className={key === "rvol" && quote?.rvol != null && quote.rvol >= 1.5 ? "hot" : ""}>
                              {index ? " · " : ""}
                              {BY_KEY.get(key)!.label} {BY_KEY.get(key)!.show(quote)}
                            </span>
                          ))}
                        </span>
                      ))}
                    </span>
                    <span className={`num watch-chg ${tone(quote?.changePct)}`}>{live ? pct(quote.changePct) : "—"}</span>
                  </button>
                  <button
                    className="watch-remove"
                    aria-label={`Remove ${symbol} from ${shownList}`}
                    title="Remove from the list"
                    onClick={() => props.onWatch("remove", shownList, symbol)}
                  >
                    ✕
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </FitList>
      {markets.length ? (
        <div className="market-context">
          <h3>Market</h3>
          {markets.map((symbol) => {
            const quote = props.quotes.get(symbol);
            const live = quote && quote.last > 0;
            return (
              <button key={symbol} onClick={() => props.onSymbol(symbol)}>
                <b>{symbol}</b>
                <span className="num">{live ? px(quote.last) : "—"}</span>
                <span className={`num ${tone(quote?.changePct)}`}>{live ? pct(quote.changePct) : "—"}</span>
              </button>
            );
          })}
        </div>
      ) : null}
    </aside>
  );
}

function ColumnMenu(props: { prefs: WatchPrefs; onChange: (next: WatchPrefs) => void }) {
  const [open, setOpen] = useState(false);
  // The watchlist column clips overflow, so the menu is placed in the viewport under its button.
  const [at, setAt] = useState<{ left: number; top: number }>({ left: 0, top: 0 });
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (event: PointerEvent) => {
      if (!box.current?.contains(event.target as Node)) setOpen(false);
    };
    window.addEventListener("pointerdown", close);
    return () => window.removeEventListener("pointerdown", close);
  }, [open]);
  const toggle = (key: ColumnKey) =>
    props.onChange({ ...props.prefs, cols: props.prefs.cols.includes(key) ? props.prefs.cols.filter((item) => item !== key) : [...props.prefs.cols, key] });
  return (
    <div className="news-menu" ref={box}>
      <button className="icon-btn sm" title="Columns and heat colour" aria-label="Watchlist columns" aria-expanded={open}
        onClick={(event) => {
          const rect = event.currentTarget.getBoundingClientRect();
          setAt({ left: Math.min(rect.left, window.innerWidth - 262), top: rect.bottom + 6 });
          setOpen((value) => !value);
        }}
      >
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
          <path d="M4 5h16M4 12h16M4 19h16M9 3v18M15 3v18" />
        </svg>
      </button>
      {open ? (
        <ul className="menu watch-cols" role="menu" style={{ left: at.left, top: at.top }}>
          <li className="menu-foot">Show under each symbol</li>
          {COLUMNS.filter((column) => column.key !== "changePct").map((column) => {
            const checked = props.prefs.cols.includes(column.key);
            return (
              <li key={column.key}>
                <button role="menuitemcheckbox" aria-checked={checked} className={checked ? "on" : ""} onClick={() => toggle(column.key)}>
                  <span className={`menu-box ${checked ? "on" : ""}`} aria-hidden="true" />
                  <span>
                    {column.label}
                    <small>{column.title}</small>
                  </span>
                </button>
              </li>
            );
          })}
          <li className="menu-foot">Row colour</li>
          {HEATS.map((item) => (
            <li key={item.key}>
              <button role="menuitemradio" aria-checked={props.prefs.heat === item.key} className={props.prefs.heat === item.key ? "on" : ""} onClick={() => props.onChange({ ...props.prefs, heat: item.key })}>
                <span className={`menu-box round ${props.prefs.heat === item.key ? "on" : ""}`} aria-hidden="true" />
                <span>{item.label}</span>
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
