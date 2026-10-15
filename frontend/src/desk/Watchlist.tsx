import { useEffect, useMemo, useState } from "react";
import { FitList } from "./fit";
import type { DeskState, Quote } from "./types";
import { num, pct, px, tone } from "./format";

type SortKey = "symbol" | "changePct" | "rvol" | "adr";

const NEW_LIST = "__new__";
// Markets feeds the market strip; Main is where the desk lands. Both can be cleared, never deleted.
const PROTECTED = new Set(["Markets", "Main"]);
const ARM_MS = 3000;
const ROW = 46;
const SORTS: { key: SortKey; label: string; title: string }[] = [
  { key: "symbol", label: "A–Z", title: "Sort by symbol" },
  { key: "changePct", label: "Chg", title: "Sort by today's change" },
  { key: "rvol", label: "RVOL", title: "Sort by volume today vs the 20-day average" },
  { key: "adr", label: "ADR", title: "Sort by average daily range" },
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
    const value = (row: (typeof items)[number]) => (sort.key === "symbol" ? row.symbol : row.quote?.[sort.key] ?? null);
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
        {SORTS.map((item) => (
          <button key={item.key} title={item.title} className={sort.key === item.key ? "on" : ""} onClick={() => pickSort(item.key)}>
            {item.label}
            {sort.key === item.key ? (sort.dir === 1 ? " ↑" : " ↓") : ""}
          </button>
        ))}
      </div>
      <FitList items={rows} rowHeight={ROW} resetKey={shownList} className="watch-rows" empty={<p className="empty">Empty list. Add a symbol above.</p>}>
        {(visible) => (
          <ul className="watch-list">
            {visible.map(({ symbol, quote }) => {
              const live = quote && quote.last > 0;
              const orders = openBySymbol.get(symbol);
              return (
                <li key={symbol} className={symbol === props.state.symbol ? "active" : ""}>
                  <button className="watch-row" onClick={() => props.onSymbol(symbol)}>
                    <span className="watch-sym">
                      <b>{symbol}</b>
                      {held.has(symbol) ? <i className="mark held" title="Open position" /> : null}
                      {orders ? <i className="mark orders" title={`${orders} working ${orders === 1 ? "order" : "orders"}`} /> : null}
                    </span>
                    <span className="num watch-last">{live ? px(quote.last) : "—"}</span>
                    <span className="watch-meta">
                      ADR {num(quote?.adr, 1, "%")} · RVOL{" "}
                      <span className={quote?.rvol != null && quote.rvol >= 1.5 ? "hot" : ""}>{num(quote?.rvol, 1, "×")}</span>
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
