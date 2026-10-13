import { useMemo, useState } from "react";
import { FitList } from "./fit";
import type { AuditEntry } from "./types";

type Props = {
  entries: AuditEntry[];
  exportUrl: string;
  onSymbol: (symbol: string) => void;
};

const GROUPS: Record<string, string[]> = {
  all: [],
  orders: ["request", "sent", "refused", "status"],
  fills: ["fill", "realized"],
  stops: ["trail"],
  desk: ["settings", "connect", "disconnect", "lock"],
};

const CLOCK = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York",
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

export function LogPanel(props: Props) {
  const [group, setGroup] = useState<keyof typeof GROUPS>("all");
  const [query, setQuery] = useState("");
  const rows = useMemo(() => {
    const kinds = GROUPS[group];
    const text = query.trim().toLowerCase();
    return props.entries.filter(
      (entry) =>
        (!kinds.length || kinds.includes(entry.kind)) &&
        (!text || `${entry.symbol} ${entry.ref} ${entry.message}`.toLowerCase().includes(text)),
    );
  }, [props.entries, group, query]);

  return (
    <div className="log">
      <div className="panel-bar">
        <div className="seg">
          {(Object.keys(GROUPS) as (keyof typeof GROUPS)[]).map((item) => (
            <button key={item} className={group === item ? "on" : ""} onClick={() => setGroup(item)}>
              {item[0].toUpperCase() + item.slice(1)}
            </button>
          ))}
        </div>
        <input className="panel-search" placeholder="Search symbol, order id or text" value={query} onChange={(event) => setQuery(event.target.value)} />
        <a className="btn ghost slim" href={props.exportUrl} download>
          Export CSV
        </a>
      </div>
      <FitList items={rows} rowHeight={24} resetKey={`${group}|${query}`} empty={<p className="empty">Nothing logged yet.</p>}>
        {(visible) => (
          <table className="log-table">
            <tbody>
              {visible.map((entry) => (
                <tr key={entry.id} onClick={() => entry.symbol && props.onSymbol(entry.symbol)} title={entry.message}>
                  <td className="mono faint">{CLOCK.format(new Date(entry.ts * 1000))}</td>
                  <td>
                    <span className={`kind ${entry.kind}`}>{entry.kind}</span>
                  </td>
                  <td>{entry.symbol}</td>
                  <td className="mono faint">{entry.ref ? `#${entry.ref.slice(0, 10)}` : ""}</td>
                  <td className="log-message">
                    {entry.message}
                    {typeof entry.data.ack_ms === "number" ? (
                      <span className="latency ib" title="Order written to IB until IB first answered">
                        IB {entry.data.ack_ms} ms
                      </span>
                    ) : null}
                    {typeof entry.data.latency_us === "number" ? (
                      <span className="latency" title="Request received to order written to IB">
                        {(entry.data.latency_us / 1000).toFixed(2)} ms
                      </span>
                    ) : null}
                    {entry.mode !== "paper" ? <span className="faint"> · {entry.mode}</span> : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </FitList>
    </div>
  );
}
