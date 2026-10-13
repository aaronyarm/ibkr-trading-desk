import { useEffect, useMemo, useRef, useState } from "react";
import type { Quote } from "./types";
import { pct, px, tone } from "./format";

const RECENT_KEY = "desk.recent.v1";

function loadRecent(): string[] {
  try {
    return JSON.parse(window.localStorage.getItem(RECENT_KEY) ?? "[]");
  } catch {
    return [];
  }
}

function saveRecent(items: string[]) {
  try {
    window.localStorage.setItem(RECENT_KEY, JSON.stringify(items.slice(0, 12)));
  } catch {
    // Storage can be off. Recent symbols are a convenience only.
  }
}

type Props = {
  symbol: string;
  lists: Record<string, string[]>;
  quotes: Map<string, Quote>;
  onPick: (symbol: string) => void;
};

/** Type a ticker or pick one from recent and watchlist symbols. Press / anywhere to focus. */
export function SymbolSearch(props: Props) {
  const [text, setText] = useState(props.symbol);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [recent, setRecent] = useState<string[]>(loadRecent);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => setText(props.symbol), [props.symbol]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (event.key !== "/" || target?.closest("input, select, textarea")) return;
      event.preventDefault();
      input.current?.focus();
      input.current?.select();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const options = useMemo(() => {
    const query = text.trim().toUpperCase();
    const pool: { symbol: string; from: string }[] = [];
    const seen = new Set<string>();
    const add = (symbol: string, from: string) => {
      if (!symbol || seen.has(symbol)) return;
      seen.add(symbol);
      pool.push({ symbol, from });
    };
    recent.forEach((symbol) => add(symbol, "Recent"));
    Object.entries(props.lists).forEach(([name, symbols]) => symbols.forEach((symbol) => add(symbol, name)));
    const matches = query && query !== props.symbol ? pool.filter((item) => item.symbol.startsWith(query)) : pool;
    const list = matches.slice(0, 8);
    if (query && /^[A-Z][A-Z0-9.]{0,7}$/.test(query) && !list.some((item) => item.symbol === query)) {
      list.unshift({ symbol: query, from: "Open" });
    }
    return list;
  }, [text, recent, props.lists, props.symbol]);

  function pick(symbol: string) {
    const next = symbol.trim().toUpperCase();
    if (!next) return;
    const updated = [next, ...recent.filter((item) => item !== next)];
    setRecent(updated);
    saveRecent(updated);
    setOpen(false);
    setText(next);
    input.current?.blur();
    if (next !== props.symbol) props.onPick(next);
  }

  return (
    <div className="symbol-search">
      <svg className="search-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
        <circle cx="11" cy="11" r="7" />
        <path d="m20 20-3.5-3.5" />
      </svg>
      <input
        ref={input}
        aria-label="Symbol"
        value={text}
        spellCheck={false}
        autoComplete="off"
        onFocus={(event) => {
          setOpen(true);
          setActive(0);
          event.currentTarget.select();
        }}
        onBlur={() => window.setTimeout(() => setOpen(false), 120)}
        onChange={(event) => {
          setText(event.target.value.toUpperCase());
          setOpen(true);
          setActive(0);
        }}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown") setActive((value) => Math.min(value + 1, options.length - 1));
          else if (event.key === "ArrowUp") setActive((value) => Math.max(value - 1, 0));
          else if (event.key === "Enter") pick(options[active]?.symbol ?? text);
          else if (event.key === "Escape") {
            setText(props.symbol);
            input.current?.blur();
          } else return;
          event.preventDefault();
          event.stopPropagation();
        }}
      />
      <kbd className="search-kbd">/</kbd>
      {open && options.length ? (
        <ul className="search-menu" role="listbox">
          {options.map((item, index) => {
            const quote = props.quotes.get(item.symbol);
            return (
              <li
                key={item.symbol}
                role="option"
                aria-selected={index === active}
                className={index === active ? "active" : ""}
                onMouseEnter={() => setActive(index)}
                onMouseDown={(event) => {
                  event.preventDefault();
                  pick(item.symbol);
                }}
              >
                <b>{item.symbol}</b>
                <span className="faint">{item.from}</span>
                <span className="num">{quote && quote.last > 0 ? px(quote.last) : ""}</span>
                <span className={`num ${tone(quote?.changePct)}`}>{quote && quote.last > 0 ? pct(quote.changePct) : ""}</span>
              </li>
            );
          })}
        </ul>
      ) : null}
    </div>
  );
}
