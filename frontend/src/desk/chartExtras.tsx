import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { SeriesMarker, Time, UTCTimestamp } from "lightweight-charts";
import type { Bar, ChartMark } from "./types";
import { useTheme, type Theme } from "./theme";

// Chart extras the trader can switch on and off for every chart at once.
export type OverlayKey = "prev" | "open" | "pm" | "orh1" | "orh5" | "h52" | "rs" | "trades" | "mid" | "donchian" | "keltner";
export const OVERLAYS: { key: OverlayKey; label: string; hint: string }[] = [
  { key: "trades", label: "My trades", hint: "Fill arrows and stop placements" },
  { key: "rs", label: "RS line vs SPY", hint: "Daily · dot = RS high before price" },
  { key: "prev", label: "Prior day H / L / C", hint: "Intraday" },
  { key: "open", label: "Today's open", hint: "Intraday" },
  { key: "pm", label: "Premarket H / L / C", hint: "Intraday · 4:00–9:30" },
  { key: "orh1", label: "ORH 1", hint: "Intraday · 1 minute opening range high" },
  { key: "orh5", label: "ORH 5", hint: "Intraday · 5 minute opening range high" },
  { key: "h52", label: "52-week high", hint: "All charts" },
  { key: "mid", label: "Day midpoint", hint: "Intraday · half the day's range" },
  { key: "donchian", label: "Donchian 20", hint: "Highest high / lowest low, 20 bars" },
  { key: "keltner", label: "Keltner bands", hint: "20 EMA ± 2 ATR(10)" },
];
export const DEFAULT_OVERLAYS: OverlayKey[] = ["trades", "rs", "prev", "open", "pm", "orh1", "orh5", "h52"];

// Line colors the Levels menu can change. Kept with the layout, in this browser only.
export type LevelColorKey = "pdh" | "pdl" | "pdc" | "pmh" | "pml" | "pmc" | "pre" | "post" | "overnight";
export type LevelColors = Record<LevelColorKey, string>;
const DARK_LEVEL_COLORS: LevelColors = {
  pdh: "#7f91a8",
  pdl: "#7f91a8",
  pdc: "#7f91a8",
  pmh: "#e7bb73",
  pml: "#e7bb73",
  pmc: "#e7bb73",
  pre: "#5b8def",
  post: "#c084fc",
  overnight: "#f0a04b",
};
const LIGHT_LEVEL_COLORS: LevelColors = {
  pdh: "#6b7c90",
  pdl: "#6b7c90",
  pdc: "#6b7c90",
  pmh: "#9a6b12",
  pml: "#9a6b12",
  pmc: "#9a6b12",
  pre: "#2563eb",
  post: "#9333ea",
  overnight: "#c2610c",
};

/** The trader's own picks over the defaults of the theme that is on. */
export function levelInk(picked: Partial<LevelColors>, theme: Theme): LevelColors {
  return { ...(theme === "light" ? LIGHT_LEVEL_COLORS : DARK_LEVEL_COLORS), ...picked };
}

const PRIOR_SWATCHES: { key: LevelColorKey; label: string }[] = [
  { key: "pdh", label: "H" },
  { key: "pdl", label: "L" },
  { key: "pdc", label: "C" },
];
const PM_SWATCHES: { key: LevelColorKey; label: string }[] = [
  { key: "pmh", label: "H" },
  { key: "pml", label: "L" },
  { key: "pmc", label: "C" },
];
const SESSION_SWATCHES: { key: LevelColorKey; label: string }[] = [
  { key: "pre", label: "Premarket" },
  { key: "post", label: "After hours" },
  { key: "overnight", label: "Overnight" },
];

/** Only the colors the trader picked, so the rest keep following the theme. */
export function levelColorsFrom(saved: Partial<LevelColors> | undefined): Partial<LevelColors> {
  const next: Partial<LevelColors> = {};
  if (!saved) return next;
  for (const key of Object.keys(DARK_LEVEL_COLORS) as LevelColorKey[]) {
    const value = saved[key];
    if (typeof value === "string" && /^#[0-9a-fA-F]{6}$/.test(value)) next[key] = value;
  }
  return next;
}

export const RS_COLOR = "#5aa9ff";
const RS_LOOKBACK = 250;

/** Price / SPY close per day, scaled so the line's first point is 100. Days SPY lacks are skipped. */
export function rsLine(bars: Bar[], benchmark: [number, number][]): { time: number; value: number }[] {
  if (!bars.length || !benchmark.length) return [];
  const spy = new Map(benchmark.map(([time, close]) => [time, close]));
  const raw = bars.filter((bar) => spy.get(bar.time)).map((bar) => ({ time: bar.time, value: bar.close / (spy.get(bar.time) as number) }));
  if (!raw.length) return [];
  const base = raw[0].value;
  return raw.map((point) => ({ time: point.time, value: (point.value / base) * 100 }));
}

/**
 * Days where RS made a new 1-year high while price did not: strength showing before the breakout.
 * `from` checks only the points from that index on: a chart rechecks just the forming bar on a tick.
 */
export function rsLeads(bars: Bar[], rs: { time: number; value: number }[], from = 1): number[] {
  const closeAt = new Map(bars.map((bar) => [bar.time, bar.close]));
  const out: number[] = [];
  for (let index = Math.max(1, from); index < rs.length; index += 1) {
    const from = Math.max(0, index - RS_LOOKBACK);
    let rsHigh = -Infinity;
    let priceHigh = -Infinity;
    for (let back = from; back < index; back += 1) {
      rsHigh = Math.max(rsHigh, rs[back].value);
      priceHigh = Math.max(priceHigh, closeAt.get(rs[back].time) ?? -Infinity);
    }
    const close = closeAt.get(rs[index].time) ?? 0;
    if (index - from >= 50 && rs[index].value > rsHigh && close <= priceHigh) out.push(rs[index].time);
  }
  return out;
}

/** The bar a moment falls in: the last bar that starts at or before it. Null before the first bar. */
export function barAt(bars: Bar[], stamp: number): number | null {
  let low = 0;
  let high = bars.length - 1;
  let found: number | null = null;
  while (low <= high) {
    const mid = (low + high) >> 1;
    if (bars[mid].time <= stamp) {
      found = bars[mid].time;
      low = mid + 1;
    } else high = mid - 1;
  }
  return found;
}

const BUY = "#4fc49d";
const SELL = "#ef7f8c";
const STOP = "#e7bb73";

/** Fills as arrows (buys under the bar, sells over it) and stop placements as small squares, one marker per bar and kind. */
export function tradeMarkers(bars: Bar[], marks: ChartMark[], daily: boolean): SeriesMarker<Time>[] {
  const out = new Map<string, SeriesMarker<Time> & { qty: number }>();
  for (const mark of marks) {
    // Daily bars are stamped at midnight UTC; a fill at 15:00 UTC belongs to that same day.
    const time = barAt(bars, daily ? Math.floor(mark.t / 86400) * 86400 : mark.t);
    if (time == null) continue;
    if (mark.kind === "fill") {
      const buy = mark.side === "BUY";
      const key = `${time}:${buy ? "b" : "s"}`;
      const qty = (out.get(key)?.qty ?? 0) + (mark.qty ?? 0);
      out.set(key, {
        time: time as UTCTimestamp,
        position: buy ? "belowBar" : "aboveBar",
        shape: buy ? "arrowUp" : "arrowDown",
        color: buy ? BUY : SELL,
        size: 1.2,
        text: `${buy ? "B" : "S"} ${qty}`,
        id: `t${key}`,
        qty,
      });
    } else {
      const key = `${time}:stop`;
      out.set(key, { time: time as UTCTimestamp, position: "belowBar", shape: "square", color: STOP, size: 0.5, text: "", id: `t${key}`, qty: 0 });
    }
  }
  return [...out.values()].map(({ qty: _qty, ...marker }) => marker);
}

/** Which symbol a chart shows: the desk's (linked, green) or one it is pinned to (blue). */
export function LinkChip(props: { link: string; symbol: string; onLink: (link: string) => void }) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (event: PointerEvent) => {
      if (!box.current?.contains(event.target as Node)) setOpen(false);
    };
    window.addEventListener("pointerdown", close);
    return () => window.removeEventListener("pointerdown", close);
  }, [open]);
  const pinned = Boolean(props.link);
  return (
    <div className="news-menu" ref={box}>
      <button
        className={`link-chip ${pinned ? "pinned" : "linked"}`}
        onClick={() => setOpen((value) => !value)}
        title={pinned ? `Pinned to ${props.link}. Click to change or follow the desk.` : "Follows the desk's symbol. Click to pin this chart to a symbol."}
      >
        <i />
        {pinned ? props.link : <span className="chip-text">Linked</span>}
      </button>
      {open ? (
        <div className="menu plain link-menu">
          <button
            className={!pinned ? "on" : ""}
            onClick={() => {
              props.onLink("");
              setOpen(false);
            }}
          >
            <span>
              Follow the desk
              <small>Shows {pinned ? "the desk's symbol" : props.symbol}</small>
            </span>
            {!pinned ? <span className="check">✓</span> : null}
          </button>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              const next = draft.trim().toUpperCase();
              if (!next) return;
              props.onLink(next);
              setDraft("");
              setOpen(false);
            }}
          >
            <input aria-label="Pin this chart to a symbol" placeholder="Pin to symbol, e.g. SPY" value={draft} spellCheck={false} onChange={(event) => setDraft(event.target.value.toUpperCase())} autoFocus />
          </form>
          <div className="link-quick">
            {["SPY", "QQQ", "IWM"].map((item) => (
              <button
                key={item}
                className={props.link === item ? "on" : ""}
                onClick={() => {
                  props.onLink(item);
                  setOpen(false);
                }}
              >
                {item}
              </button>
            ))}
          </div>
        </div>
      ) : null}
    </div>
  );
}

// Moving averages and the volume average: each can lose its header label, its line, or both.
export type StudyKey = "e10" | "e20" | "s50" | "e9" | "vwap" | "volma";
export type StudyShow = { line: boolean; label: boolean };
export type Studies = Partial<Record<StudyKey, StudyShow>>;
export const STUDY_ROWS: { key: StudyKey; label: string; daily: boolean | null }[] = [
  { key: "e10", label: "10 EMA", daily: true },
  { key: "e20", label: "20 EMA", daily: true },
  { key: "s50", label: "50 SMA", daily: true },
  { key: "e9", label: "9 EMA", daily: false },
  { key: "vwap", label: "VWAP", daily: false },
  { key: "volma", label: "Volume average (50)", daily: null },
];

export function studyShow(studies: Studies, key: string): StudyShow {
  return studies[key as StudyKey] ?? { line: true, label: true };
}

export function StudiesMenu(props: { studies: Studies; daily: boolean; onChange: (next: Studies) => void }) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (event: PointerEvent) => {
      if (!box.current?.contains(event.target as Node)) setOpen(false);
    };
    window.addEventListener("pointerdown", close);
    return () => window.removeEventListener("pointerdown", close);
  }, [open]);
  const rows = STUDY_ROWS.filter((row) => row.daily === null || row.daily === props.daily);
  const set = (key: StudyKey, part: keyof StudyShow, value: boolean) => {
    const now = studyShow(props.studies, key);
    // A line that is hidden has no value to label.
    const next = part === "line" && !value ? { line: false, label: false } : part === "label" && value ? { line: true, label: true } : { ...now, [part]: value };
    props.onChange({ ...props.studies, [key]: next });
  };
  return (
    <div className="news-menu" ref={box}>
      <button className="chip-toggle on" onClick={() => setOpen((value) => !value)} aria-haspopup="menu" aria-expanded={open} title="Moving averages and volume average: labels and lines">
        <svg className="chip-icon" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
          <path d="M3 17c4-7 7-7 10-3s5 3 8-4" />
        </svg>
        <span className="chip-text">Studies</span>
        <svg width="9" height="9" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" aria-hidden="true">
          <path d="m6 9 6 6 6-6" />
        </svg>
      </button>
      {open ? (
        <div className="menu studies-menu" role="menu">
          <div className="studies-head">
            <span />
            <span>Label</span>
            <span>Line</span>
          </div>
          {rows.map((row) => {
            const show = studyShow(props.studies, row.key);
            return (
              <div key={row.key} className="studies-row">
                <span>{row.label}</span>
                <input type="checkbox" aria-label={`${row.label} label in the header`} checked={show.label} onChange={(event) => set(row.key, "label", event.target.checked)} />
                <input type="checkbox" aria-label={`${row.label} line on the chart`} checked={show.line} onChange={(event) => set(row.key, "line", event.target.checked)} />
              </div>
            );
          })}
          <div className="studies-foot">
            <button className="link" onClick={() => props.onChange(Object.fromEntries(rows.map((row) => [row.key, { line: studyShow(props.studies, row.key).line, label: false }])) as Studies)}>
              Hide all labels
            </button>
            <button className="link" onClick={() => props.onChange({})}>
              Show all
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}

function Swatches(props: {
  items: { key: LevelColorKey; label: string }[];
  colors: LevelColors;
  name: string;
  onChange: (key: LevelColorKey, value: string) => void;
}) {
  return (
    <div className="level-swatches" onPointerDown={(event) => event.stopPropagation()}>
      {props.items.map((item) => (
        <label key={item.key} className="level-swatch">
          <input
            type="color"
            aria-label={`${props.name} ${item.label} color`}
            value={props.colors[item.key]}
            onChange={(event) => props.onChange(item.key, event.target.value)}
          />
          <span>{item.label}</span>
        </label>
      ))}
    </div>
  );
}

export function OverlayMenu(props: {
  on: OverlayKey[];
  onChange: (next: OverlayKey[]) => void;
  picked: Partial<LevelColors>;
  onColors: (next: Partial<LevelColors>) => void;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (event: PointerEvent) => {
      if (!box.current?.contains(event.target as Node)) setOpen(false);
    };
    window.addEventListener("pointerdown", close);
    return () => window.removeEventListener("pointerdown", close);
  }, [open]);
  // The chart cuts off what hangs below it, so the menu ends inside the chart and scrolls.
  const list = useRef<HTMLUListElement>(null);
  useLayoutEffect(() => {
    if (!open) return;
    const fit = () => {
      const menu = list.current;
      const pane = menu?.closest(".pane");
      if (!menu || !pane) return;
      const bottom = Math.min(pane.getBoundingClientRect().bottom, window.innerHeight);
      const top = box.current!.getBoundingClientRect().bottom + 6;
      menu.style.maxHeight = `${Math.max(60, bottom - top - 8)}px`;
    };
    fit();
    const watch = new ResizeObserver(fit);
    const pane = box.current?.closest(".pane");
    if (pane) watch.observe(pane);
    return () => watch.disconnect();
  }, [open]);
  const count = props.on.length;
  const colors = levelInk(props.picked, useTheme());
  const paint = (key: LevelColorKey, value: string) => props.onColors({ ...props.picked, [key]: value });
  const swatches = (key: OverlayKey) => (key === "prev" ? PRIOR_SWATCHES : key === "pm" ? PM_SWATCHES : null);
  return (
    <div className="news-menu" ref={box}>
      <button className={`chip-toggle ${count ? "on" : ""}`} onClick={() => setOpen((value) => !value)} aria-haspopup="menu" aria-expanded={open} title="Levels and studies on every chart">
        <svg className="chip-icon" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="m12 3 9 5-9 5-9-5 9-5zM3 13l9 5 9-5" />
        </svg>
        <span className="chip-text">Levels</span> <span className="faint">{count}</span>
        <svg width="9" height="9" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" aria-hidden="true">
          <path d="m6 9 6 6 6-6" />
        </svg>
      </button>
      {open ? (
        <ul className="menu levels-menu" role="menu" ref={list}>
          {OVERLAYS.map((item) => {
            const checked = props.on.includes(item.key);
            const row = swatches(item.key);
            return (
              <li key={item.key}>
                <button
                  role="menuitemcheckbox"
                  aria-checked={checked}
                  className={checked ? "on" : ""}
                  onClick={() => props.onChange(checked ? props.on.filter((key) => key !== item.key) : [...props.on, item.key])}
                >
                  <span className={`menu-box ${checked ? "on" : ""}`} aria-hidden="true" />
                  <span>
                    {item.label}
                    <small>{item.hint}</small>
                  </span>
                </button>
                {row && checked ? <Swatches items={row} colors={colors} name={item.label} onChange={paint} /> : null}
              </li>
            );
          })}
          <li className="level-sessions">
            <span>Session candles</span>
            <Swatches items={SESSION_SWATCHES} colors={colors} name="Session" onChange={paint} />
          </li>
        </ul>
      ) : null}
    </div>
  );
}
