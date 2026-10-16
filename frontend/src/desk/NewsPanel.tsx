import { useEffect, useMemo, useState } from "react";
import { FitList } from "./fit";
import { SENTIMENT_COLOR, ago, newsTime } from "./news";
import type { NewsBrief, NewsDetail } from "./types";

export type NewsFocus = { label: string; ids: string[] } | null;
type Filter = "all" | "positive" | "negative" | "neutral";

type Props = {
  symbol: string;
  news: NewsBrief[];
  status: string;
  details: Map<string, NewsDetail>;
  focus: NewsFocus;
  onClearFocus: () => void;
  onGoto: (time: number) => void;
  onNeedDetails: (ids: string[]) => void;
};

export function NewsPanel(props: Props) {
  const [filter, setFilter] = useState<Filter>("all");
  const [query, setQuery] = useState("");

  const rows = useMemo(() => {
    const focus = props.focus ? new Set(props.focus.ids) : null;
    const text = query.trim().toLowerCase();
    return props.news
      .filter((item) => !focus || focus.has(item.id))
      .filter((item) => filter === "all" || item.sentiment === filter)
      .filter((item) => !text || item.title.toLowerCase().includes(text) || item.publisher.toLowerCase().includes(text))
      .slice()
      .sort((a, b) => b.time - a.time);
  }, [props.news, props.focus, filter, query]);

  const counts = useMemo(() => {
    const out = { all: props.news.length, positive: 0, negative: 0, neutral: 0 };
    for (const item of props.news) if (item.sentiment) out[item.sentiment] += 1;
    return out;
  }, [props.news]);

  return (
    <div className="news">
      <div className="panel-bar">
        <div className="seg">
          {(["all", "positive", "negative", "neutral"] as Filter[]).map((item) => (
            <button key={item} className={filter === item ? "on" : ""} onClick={() => setFilter(item)}>
              {item === "all" ? "All" : item[0].toUpperCase() + item.slice(1)}
              <span className="faint"> {counts[item]}</span>
            </button>
          ))}
        </div>
        <input className="panel-search" placeholder="Search headlines" value={query} onChange={(event) => setQuery(event.target.value)} />
        {props.focus ? (
          <button className="focus-chip" onClick={props.onClearFocus} title="Show all news">
            {props.focus.label} <span aria-hidden="true">✕</span>
          </button>
        ) : null}
        {props.status ? <span className="panel-status" title={props.status}>{props.status}</span> : null}
      </div>
      <FitList
        items={rows}
        rowHeight={30}
        resetKey={`${props.symbol}|${filter}|${query}|${props.focus?.label ?? ""}`}
        empty={<p className="empty">{props.news.length ? "No story matches." : `No news from Massive for ${props.symbol} in the last year.`}</p>}
      >
        {(visible) => <NewsRows items={visible} details={props.details} onGoto={props.onGoto} onNeedDetails={props.onNeedDetails} />}
      </FitList>
    </div>
  );
}

function articleHref(url: string | undefined): string | null {
  if (!url) return null;
  const text = url.trim();
  if (text.startsWith("https://") || text.startsWith("http://")) return text;
  return null;
}

function NewsRows(props: {
  items: NewsBrief[];
  details: Map<string, NewsDetail>;
  onGoto: (time: number) => void;
  onNeedDetails: (ids: string[]) => void;
}) {
  const need = props.items.filter((item) => !props.details.has(item.id)).map((item) => item.id);
  const needKey = need.join(",");
  useEffect(() => {
    if (need.length) props.onNeedDetails(need);
  }, [needKey]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <ul className="news-list">
      {props.items.map((item) => {
        const detail = props.details.get(item.id);
        const href = articleHref(detail?.url);
        return (
          <li
            key={item.id}
            onClick={() => props.onGoto(item.time)}
            title={detail?.reason ? `Massive: ${detail.reason}` : "Show on the chart"}
          >
            <span className="news-dot" style={{ background: SENTIMENT_COLOR[item.sentiment ?? "none"] }} />
            <span className="news-when" title={newsTime(item.time)}>
              {ago(item.time)}
            </span>
            <span className="news-pub">{item.publisher}</span>
            <span className="news-title">{item.title}</span>
            <span className={`tag ${item.sentiment ?? ""}`}>{item.sentiment ?? "—"}</span>
            {href ? (
              <a className="news-open" href={href} target="_blank" rel="noreferrer noopener" onClick={(event) => event.stopPropagation()} title="Open the article">
                ↗
              </a>
            ) : (
              <span className="news-open faint">↗</span>
            )}
          </li>
        );
      })}
    </ul>
  );
}
