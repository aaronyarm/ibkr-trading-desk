import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";

/**
 * Most desk lists do not scroll. A list measures its box, shows the rows that fit,
 * and pages through the rest. The mouse wheel turns pages.
 * The positions, orders and fills tables scroll instead (ScrollList).
 */
export function useFitRows(rowHeight: number, reserve = 0) {
  const ref = useRef<HTMLDivElement>(null);
  const [rows, setRows] = useState(6);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => setRows(Math.max(1, Math.floor((el.clientHeight - reserve) / rowHeight)));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [rowHeight, reserve]);
  return { ref, rows };
}

export function usePaged<T>(items: T[], rows: number, resetKey?: unknown) {
  const [page, setPage] = useState(0);
  const pages = Math.max(1, Math.ceil(items.length / rows));
  const current = Math.min(page, pages - 1);
  useEffect(() => setPage(0), [resetKey]);
  return {
    page: current,
    pages,
    setPage,
    visible: items.slice(current * rows, current * rows + rows),
    onWheel: (event: React.WheelEvent) => {
      if (pages <= 1 || Math.abs(event.deltaY) < 4) return;
      setPage((value) => Math.max(0, Math.min(pages - 1, Math.min(value, pages - 1) + (event.deltaY > 0 ? 1 : -1))));
    },
  };
}

export function Pager(props: { page: number; pages: number; onPage: (page: number) => void; total?: number }) {
  if (props.pages <= 1) return null;
  return (
    <div className="pager" onPointerDown={(event) => event.stopPropagation()}>
      <button aria-label="Previous page" disabled={props.page === 0} onClick={() => props.onPage(props.page - 1)}>
        ‹
      </button>
      <span className="num">
        {props.page + 1}/{props.pages}
      </span>
      <button aria-label="Next page" disabled={props.page >= props.pages - 1} onClick={() => props.onPage(props.page + 1)}>
        ›
      </button>
    </div>
  );
}

/** A box that fills its parent and scrolls its rows under a fixed table head. */
export function ScrollList<T>(props: { items: T[]; className?: string; empty?: ReactNode; children: (items: T[]) => ReactNode }) {
  return (
    <div className={`fit scroll ${props.className ?? ""}`}>
      {props.items.length === 0 && props.empty ? props.empty : props.children(props.items)}
    </div>
  );
}

/** A box that fills its parent, never scrolls, and pages its rows. */
export function FitList<T>(props: {
  items: T[];
  rowHeight: number;
  reserve?: number;
  resetKey?: unknown;
  className?: string;
  empty?: ReactNode;
  children: (visible: T[]) => ReactNode;
}) {
  const { ref, rows } = useFitRows(props.rowHeight, props.reserve ?? 0);
  const paged = usePaged(props.items, rows, props.resetKey);
  return (
    <div className={`fit ${props.className ?? ""}`} ref={ref} onWheel={paged.onWheel}>
      {props.items.length === 0 && props.empty ? props.empty : props.children(paged.visible)}
      <Pager page={paged.page} pages={paged.pages} onPage={paged.setPage} />
    </div>
  );
}
