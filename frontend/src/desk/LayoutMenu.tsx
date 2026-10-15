import { useEffect, useRef, useState } from "react";
import type { Layout } from "./layout";
import type { Pane } from "./types";

export type SavedLayout = {
  name: string;
  layout: Layout;
  // link is missing in layouts saved before charts could be pinned.
  panes: { id: string; barSize: string; range: string; ext: boolean; link?: string }[];
};

const KEY = "desk.layouts.v1";

function load(): SavedLayout[] {
  try {
    return JSON.parse(window.localStorage.getItem(KEY) ?? "[]");
  } catch {
    return [];
  }
}

function store(items: SavedLayout[]): void {
  try {
    window.localStorage.setItem(KEY, JSON.stringify(items));
  } catch {
    // Storage can be off in a private window. Layouts then last for this visit only.
  }
}

/** Named layouts: panel sizes, chart count and each chart's timeframe, saved in this browser. */
export function LayoutMenu(props: { current: Layout; panes: Pane[]; onApply: (saved: SavedLayout) => void }) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<SavedLayout[]>(load);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const close = (event: PointerEvent) => {
      if (!box.current?.contains(event.target as Node)) setOpen(false);
    };
    window.addEventListener("pointerdown", close);
    return () => window.removeEventListener("pointerdown", close);
  }, [open]);

  function save() {
    const name = window.prompt("Name this layout", `Layout ${items.length + 1}`)?.trim();
    if (!name) return;
    const entry: SavedLayout = {
      name,
      layout: props.current,
      panes: props.panes.map((pane) => ({ id: pane.id, barSize: pane.barSize, range: pane.range, ext: pane.ext, link: pane.link })),
    };
    const next = [...items.filter((item) => item.name !== name), entry];
    setItems(next);
    store(next);
  }

  function remove(name: string) {
    const next = items.filter((item) => item.name !== name);
    setItems(next);
    store(next);
  }

  return (
    <div className="layout-menu" ref={box}>
      <button className={open ? "on" : ""} onClick={() => setOpen((value) => !value)} title="Saved layouts" aria-haspopup="menu" aria-expanded={open}>
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
          <path d="M5 4h14a1 1 0 0 1 1 1v15l-8-4-8 4V5a1 1 0 0 1 1-1z" />
        </svg>
      </button>
      {open ? (
        <div className="menu plain layouts" role="menu">
          {items.length === 0 ? <p className="quiet" style={{ margin: "4px 8px" }}>No saved layouts yet.</p> : null}
          {items.map((item) => (
            <div key={item.name} className="layout-item">
              <button
                onClick={() => {
                  props.onApply(item);
                  setOpen(false);
                }}
              >
                <span>{item.name}</span>
                <small>{describe(item)}</small>
              </button>
              <button className="x" onClick={() => remove(item.name)} aria-label={`Delete ${item.name}`} title="Delete">
                ✕
              </button>
            </div>
          ))}
          <button className="layout-save" onClick={save}>
            + Save current layout…
          </button>
        </div>
      ) : null}
    </div>
  );
}

/** "2 charts side by side · 1 day + 5 min", naming a pinned chart's symbol. */
function describe(item: SavedLayout): string {
  const charts = item.layout.charts ?? 2;
  const shape = charts === 1 ? "1 chart" : charts === 4 ? "4 charts" : `2 charts ${item.layout.dir === "row" ? "side by side" : "stacked"}`;
  const shown = charts === 1 ? item.panes.filter((pane) => pane.id === item.layout.single) : item.panes.slice(0, charts);
  return `${shape} · ${shown.map((pane) => (pane.link ? `${pane.link} ${pane.barSize}` : pane.barSize)).join(" + ")}`;
}
