import { useEffect, useMemo, useState } from "react";
import { SENTIMENT_COLOR, ago, newsTime } from "./news";
import type { NewsBrief, NewsDetail, Sentiment } from "./types";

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

const PAGE = 120;

export function NewsPanel(props: Props) {
  const [filter, setFilter] = useState<Filter>("all");
  const [query, setQuery] = useState("");
  const [limit, setLimit] = useState(PAGE);

  useEffect(() => setLimit(PAGE), [props.symbol, props.focus, filter, query]);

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

  const visible = rows.slice(0, limit);
  const need = visible.slice(0, 40).filter((item) => !props.details.has(item.id)).map((item) => item.id);
  const needKey = need.join(",");
  useEffect(() => {
    if (need.length) props.onNeedDetails(need);
  }, [needKey]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="news">
      <div className="news-bar">
        <div className="seg">
          {(["all", "positive", "negative", "neutral"] as Filter[]).map((item) => (
            <button key={item} className={filter === item ? "on" : ""} onClick={() => setFilter(item)}>
              {item === "all" ? "All" : item[0].toUpperCase() + item.slice(1)}
              <span className="faint"> {counts[item]}</span>
            </button>
          ))}
        </div>
        <input className="news-search" placeholder="Search headlines" value={query} onChange={(event) => setQuery(event.target.value)} />
        {props.focus ? (
          <button className="focus-chip" onClick={props.onClearFocus} title="Show all news">
            {props.focus.label} <span aria-hidden="true">✕</span>
          </button>
        ) : null}
      </div>
      {props.status ? <p className="news-status">{props.status}</p> : null}
      {rows.length === 0 ? (
        <p className="empty">{props.news.length ? "No story matches." : props.status ? "" : `No news from Massive for ${props.symbol} in the last year.`}</p>
      ) : null}
      <ul className="news-list">
        {visible.map((item) => {
          const detail = props.details.get(item.id);
          return (
            <li key={item.id} onClick={() => props.onGoto(item.time)} title="Show on the chart">
              <span className="news-dot" style={{ background: SENTIMENT_COLOR[item.sentiment ?? "none"] }} />
              <div className="news-body">
                <div className="news-meta">
                  <span title={newsTime(item.time)}>{ago(item.time)}</span>
                  <span>{item.publisher}</span>
                  <SentimentTag value={item.sentiment} />
                  {detail && detail.tickers.length > 1 ? <span className="faint">{detail.tickers.slice(0, 6).join(" · ")}</span> : null}
                </div>
                {detail?.url ? (
                  <a className="news-title" href={detail.url} target="_blank" rel="noreferrer noopener" onClick={(event) => event.stopPropagation()}>
                    {item.title}
                  </a>
                ) : (
                  <span className="news-title">{item.title}</span>
                )}
                {detail?.reason ? <p className="news-reason">{detail.reason}</p> : null}
              </div>
            </li>
          );
        })}
      </ul>
      {rows.length > limit ? (
        <button className="btn ghost wide" onClick={() => setLimit((value) => value + PAGE)}>
          Show {Math.min(PAGE, rows.length - limit)} more of {rows.length - limit}
        </button>
      ) : null}
      <p className="news-credit">News and sentiment from Massive.</p>
    </div>
  );
}

function SentimentTag(props: { value: Sentiment }) {
  if (!props.value) return <span className="tag">not scored</span>;
  return <span className={`tag ${props.value}`}>{props.value}</span>;
}
