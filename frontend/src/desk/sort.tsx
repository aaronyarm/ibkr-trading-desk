import { useMemo, useState, type ReactNode } from "react";

type Value = string | number | null | undefined;
type Sort<K extends string> = { key: K; dir: 1 | -1 } | null;

function load<K extends string>(storeKey: string, keys: K[]): Sort<K> {
  try {
    const saved = JSON.parse(localStorage.getItem(storeKey) ?? "null");
    if (saved && keys.includes(saved.key) && (saved.dir === 1 || saved.dir === -1)) return saved;
  } catch {
    // no storage: start unsorted
  }
  return null;
}

/**
 * Click a header to sort by it: up, then down, then back to the desk's own order.
 * Empty values always sort last. The choice is remembered per table.
 */
export function useSort<T, K extends string>(storeKey: string, columns: Record<K, (row: T) => Value>, rows: T[]) {
  const keys = Object.keys(columns) as K[];
  const [sort, setSort] = useState<Sort<K>>(() => load(storeKey, keys));

  function pick(key: K) {
    const next: Sort<K> = sort?.key !== key ? { key, dir: 1 } : sort.dir === 1 ? { key, dir: -1 } : null;
    setSort(next);
    try {
      localStorage.setItem(storeKey, JSON.stringify(next));
    } catch {
      // not remembered, still sorted
    }
  }

  const sorted = useMemo(() => {
    if (!sort) return rows;
    const value = columns[sort.key];
    return [...rows].sort((a, b) => {
      const left = value(a);
      const right = value(b);
      if (left == null || left === "") return right == null || right === "" ? 0 : 1;
      if (right == null || right === "") return -1;
      const order = typeof left === "number" && typeof right === "number" ? left - right : String(left).localeCompare(String(right));
      return order * sort.dir;
    });
    // columns is rebuilt each render; the key and direction decide the order
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows, sort]);

  function th(key: K, label: ReactNode, title?: string) {
    const on = sort?.key === key;
    return (
      <th
        key={key}
        className={`sortable${on ? " sorted" : ""}`}
        title={title}
        aria-sort={on ? (sort.dir === 1 ? "ascending" : "descending") : undefined}
        onClick={() => pick(key)}
      >
        {label}
        {on ? (sort.dir === 1 ? " ↑" : " ↓") : ""}
      </th>
    );
  }

  return { sorted, th };
}
