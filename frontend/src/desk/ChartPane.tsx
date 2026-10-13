import { useEffect, useMemo, useRef, useState } from "react";
import {
  ColorType,
  CrosshairMode,
  LineStyle,
  createChart,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { ema, sma, vwap } from "./indicators";
import { SENTIMENT_COLOR, bucketNews, bucketTone, newsTime, type Bucket } from "./news";
import type { Bar, NewsBrief, NewsDetail, WorkingOrder } from "./types";
import type { NewsMode } from "./layout";
import { compact, orderPrice, px, roundPx } from "./format";

type Command = { id: number; type: "fit" | "in" | "out" | "hline" } | null;
type Point = { time: number; value: number };
type Overlay = { key: string; label: string; color: string; calc: (bars: Bar[]) => Point[] };
export type Goto = { id: number; time: number } | null;

const C = {
  bg: "#0f131a",
  text: "#8592a6",
  grid: "rgba(31,38,50,0.7)",
  border: "#1f2632",
  up: "#2ebd85",
  down: "#f0616d",
  stop: "#e8b04a",
  accent: "#6e9bff",
  orh: "#a78bfa",
  avg: "#8592a6",
};
const DAILY = ["1 day", "1 week", "1 month"];
// Daily bars are stamped at midnight UTC of their session date.
const DAY_LABEL = new Intl.DateTimeFormat("en-US", { timeZone: "UTC", month: "short", day: "numeric" });

function overlaysFor(barSize: string): Overlay[] {
  if (DAILY.includes(barSize)) {
    return [
      { key: "e10", label: "EMA 10", color: C.accent, calc: (bars) => ema(bars, 10) },
      { key: "e20", label: "EMA 20", color: C.orh, calc: (bars) => ema(bars, 20) },
      { key: "s50", label: "SMA 50", color: C.stop, calc: (bars) => sma(bars, 50) },
    ];
  }
  return [
    { key: "e9", label: "EMA 9", color: C.accent, calc: (bars) => ema(bars, 9) },
    { key: "vwap", label: "VWAP", color: C.stop, calc: (bars) => vwap(bars, true) },
  ];
}

type Props = {
  paneId: string;
  symbol: string;
  barSize: string;
  range: string;
  bars: Bar[];
  error: string;
  ext: boolean;
  fitKey: string;
  orders: WorkingOrder[];
  avgCost: number | null;
  openingRange: { m1: number | null; m5: number | null };
  trailLevel: number | null;
  news: NewsBrief[];
  newsMode: NewsMode;
  details: Map<string, NewsDetail>;
  focused: boolean;
  maximized: boolean;
  armed: "trim" | "move" | null;
  command: Command;
  goto: Goto;
  onFocus: () => void;
  onRange: (barSize: string, range: string, ext?: boolean) => void;
  onModify: (orderId: string, price: number) => void;
  onTrimClick: (price: number) => void;
  onDisarm: () => void;
  onNewsMode: (mode: NewsMode) => void;
  onMaximize: () => void;
  onNewsHover: (ids: string[]) => void;
  onNewsOpen: (bucket: Bucket, label: string) => void;
  barSizes: string[];
  ranges: string[];
};

type Hover = { bar: Bar; bucket: Bucket | null; x: number; y: number } | null;

function orderLine(order: WorkingOrder): { color: string; title: string } {
  if (order.side === "BUY" && order.type.startsWith("STP")) return { color: C.orh, title: "Buy stop" };
  if (order.type.startsWith("STP")) return { color: C.stop, title: order.active ? "Stop" : "Stop · waits" };
  return { color: order.side === "BUY" ? C.up : C.accent, title: `${order.side === "BUY" ? "Buy" : "Sell"} limit` };
}

export function ChartPane(props: Props) {
  const plotRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volumeRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  const overlayRef = useRef<Map<string, ISeriesApi<"Line">>>(new Map());
  const lines = useRef<Map<string, IPriceLine>>(new Map());
  const cross = useRef<number | null>(null);
  const drag = useRef<{ id: string; origin: number; price: number } | null>(null);
  const signature = useRef("");
  const shown = useRef(0);
  const [hover, setHover] = useState<Hover>(null);
  const [flash, setFlash] = useState<number | null>(null);
  const overlays = useMemo(() => overlaysFor(props.barSize), [props.barSize]);
  const intraday = !DAILY.includes(props.barSize);

  const orderKey = useMemo(
    () => props.orders.map((order) => `${order.id}:${order.type}:${orderPrice(order)}:${order.active}`).join("|"),
    [props.orders],
  );
  const ordersRef = useRef(props.orders);
  ordersRef.current = props.orders;

  // Bars by time for the crosshair legend, buckets of news by bar for markers and tooltips.
  const byTime = useMemo(() => new Map(props.bars.map((bar) => [bar.time, bar])), [props.bars]);
  const buckets = useMemo(
    () => {
      if (props.newsMode === "off") return new Map<number, Bucket>();
      const shown = props.newsMode === "all" ? props.news : props.news.filter((item) => item.sentiment === props.newsMode);
      return bucketNews(props.bars, shown, props.barSize);
    },
    [props.bars, props.news, props.barSize, props.newsMode],
  );
  const barLabel = (time: number) => (intraday ? newsTime(time) : DAY_LABEL.format(new Date(time * 1000)));
  const live = useRef({ byTime, buckets, armed: props.armed, onNewsOpen: props.onNewsOpen, onNewsHover: props.onNewsHover, barLabel });
  live.current = { byTime, buckets, armed: props.armed, onNewsOpen: props.onNewsOpen, onNewsHover: props.onNewsHover, barLabel };

  useEffect(() => {
    const el = plotRef.current;
    if (!el) return;
    const chart = createChart(el, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: C.bg }, textColor: C.text, fontFamily: "Inter, system-ui, sans-serif", fontSize: 11 },
      grid: { vertLines: { color: C.grid }, horzLines: { color: C.grid } },
      rightPriceScale: { borderColor: C.border, scaleMargins: { top: 0.1, bottom: 0.2 } },
      timeScale: { borderColor: C.border, timeVisible: !DAILY.includes(props.barSize), secondsVisible: false, rightOffset: 4 },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: "#566174", labelBackgroundColor: "#2b3442" },
        horzLine: { color: "#566174", labelBackgroundColor: "#2b3442" },
      },
    });
    const candles = chart.addCandlestickSeries({
      upColor: C.up,
      downColor: C.down,
      borderUpColor: C.up,
      borderDownColor: C.down,
      wickUpColor: C.up,
      wickDownColor: C.down,
    });
    const volume = chart.addHistogramSeries({ priceFormat: { type: "volume" }, priceScaleId: "vol" });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });
    overlayRef.current = new Map(
      overlays.map((overlay) => [
        overlay.key,
        chart.addLineSeries({ color: overlay.color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false }),
      ]),
    );
    chart.subscribeCrosshairMove((param) => {
      cross.current = param.point ? candles.coordinateToPrice(param.point.y) : null;
      const time = typeof param.time === "number" ? param.time : null;
      const bar = time == null ? undefined : live.current.byTime.get(time);
      if (!param.point || !bar) {
        setHover(null);
        return;
      }
      const bucket = live.current.buckets.get(bar.time) ?? null;
      setHover({ bar, bucket, x: param.point.x, y: param.point.y });
      if (bucket) live.current.onNewsHover(bucket.items.slice(0, 5).map((item) => item.id));
    });
    chart.subscribeClick((param) => {
      if (live.current.armed || typeof param.time !== "number") return;
      const bucket = live.current.buckets.get(param.time);
      if (bucket) live.current.onNewsOpen(bucket, `${bucket.items.length} on ${live.current.barLabel(bucket.time)}`);
    });
    chartRef.current = chart;
    candleRef.current = candles;
    volumeRef.current = volume;
    signature.current = "";
    return () => {
      chart.remove();
      chartRef.current = null;
      candleRef.current = null;
      volumeRef.current = null;
      overlayRef.current.clear();
      lines.current.clear();
    };
  }, [props.barSize, overlays]);

  const computed = useMemo(
    () => overlays.map((overlay) => ({ ...overlay, points: overlay.calc(props.bars) })),
    [overlays, props.bars],
  );

  // Pre- and post-market bars draw dimmed so the regular session stands out.
  const candle = (bar: Bar) => {
    const base = { time: bar.time as UTCTimestamp, open: bar.open, high: bar.high, low: bar.low, close: bar.close };
    if (!intraday || inSession(bar.time)) return base;
    const tint = bar.close >= bar.open ? "rgba(46,189,133,0.32)" : "rgba(240,97,109,0.32)";
    return { ...base, color: tint, borderColor: tint, wickColor: tint };
  };

  useEffect(() => {
    const chart = chartRef.current;
    const candles = candleRef.current;
    if (!chart || !candles || props.bars.length === 0) return;
    const nextSig = `${props.symbol}|${props.barSize}|${props.range}|${props.bars[0]?.time}`;
    const volumeColor = (bar: Bar) => (bar.close >= bar.open ? "rgba(46,189,133,0.35)" : "rgba(240,97,109,0.35)");
    const grew = props.bars.length - shown.current;
    if (signature.current !== nextSig || grew < 0 || grew > 1) {
      candles.setData(props.bars.map(candle));
      volumeRef.current?.setData(props.bars.map((bar) => ({ time: bar.time as UTCTimestamp, value: bar.volume, color: volumeColor(bar) })));
      for (const overlay of computed) {
        overlayRef.current.get(overlay.key)?.setData(overlay.points.map((point) => ({ time: point.time as UTCTimestamp, value: point.value })));
      }
      if (signature.current !== nextSig) chart.timeScale().fitContent();
      signature.current = nextSig;
      shown.current = props.bars.length;
      return;
    }
    const bar = props.bars[props.bars.length - 1];
    const time = bar.time as UTCTimestamp;
    candles.update(candle(bar));
    volumeRef.current?.update({ time, value: bar.volume, color: volumeColor(bar) });
    for (const overlay of computed) {
      const last = overlay.points[overlay.points.length - 1];
      if (last) overlayRef.current.get(overlay.key)?.update({ time: last.time as UTCTimestamp, value: last.value });
    }
    shown.current = props.bars.length;
  }, [props.bars, props.symbol, props.barSize, props.range, computed]);

  // News markers: one per bar, sized by how many stories, coloured by Massive's sentiment.
  const markerKey = useMemo(
    () => [...buckets.values()].map((bucket) => `${bucket.time}:${bucket.items.length}:${bucketTone(bucket)}`).join("|") + `|${flash}`,
    [buckets, flash],
  );
  useEffect(() => {
    const candles = candleRef.current;
    if (!candles) return;
    const markers: SeriesMarker<Time>[] = [...buckets.values()]
      .sort((a, b) => a.time - b.time)
      .map((bucket) => {
        const count = bucket.items.length;
        return {
          time: bucket.time as UTCTimestamp,
          position: "aboveBar" as const,
          shape: "circle" as const,
          color: SENTIMENT_COLOR[bucketTone(bucket)],
          // Small dots for a single story; the count shows once a bar has a cluster.
          size: Math.min(1.8, 0.45 + Math.log2(count + 1) * 0.3),
          text: count >= 3 ? String(count) : "",
          id: `n${bucket.time}`,
        };
      });
    if (flash != null) {
      markers.push({ time: flash as UTCTimestamp, position: "belowBar", shape: "arrowUp", color: C.accent, size: 1.6, text: "" });
      markers.sort((a, b) => (a.time as number) - (b.time as number));
    }
    candles.setMarkers(markers);
  }, [markerKey, props.barSize]); // eslint-disable-line react-hooks/exhaustive-deps

  // Jump to a story picked in the news list, then point at its bar.
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart || !props.goto || props.bars.length === 0) return;
    const target = bucketNews(props.bars, [{ id: "goto", time: props.goto.time, title: "", publisher: "", sentiment: null }], props.barSize);
    const bar = [...target.keys()][0];
    if (bar == null) return;
    const index = props.bars.findIndex((item) => item.time === bar);
    const range = chart.timeScale().getVisibleLogicalRange();
    const span = range ? Math.max(30, range.to - range.from) : 80;
    chart.timeScale().setVisibleLogicalRange({ from: index - span / 2, to: index + span / 2 });
    setFlash(bar);
    const timer = window.setTimeout(() => setFlash(null), 2600);
    return () => window.clearTimeout(timer);
  }, [props.goto]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    let frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => chartRef.current?.timeScale().fitContent());
    });
    return () => cancelAnimationFrame(frame);
  }, [props.fitKey]);

  const orh1 = intraday ? props.openingRange.m1 : null;
  const orh5 = intraday ? props.openingRange.m5 : null;

  useEffect(() => {
    const candles = candleRef.current;
    if (!candles || drag.current) return;
    for (const line of lines.current.values()) candles.removePriceLine(line);
    lines.current.clear();
    const add = (key: string, price: number, color: string, title: string, style = LineStyle.Solid, width: 1 | 2 = 1) =>
      lines.current.set(key, candles.createPriceLine({ price, color, title, lineStyle: style, lineWidth: width }));
    if (props.avgCost) add("avg", props.avgCost, C.avg, "Avg", LineStyle.Dashed);
    if (orh1) add("orh1", orh1, C.orh, "ORH 1", LineStyle.Dotted);
    if (orh5 && orh5 !== orh1) add("orh5", orh5, C.orh, "ORH 5", LineStyle.Dotted);
    if (props.trailLevel) add("trail", props.trailLevel, C.stop, "Trail", LineStyle.SparseDotted);
    for (const order of ordersRef.current) {
      const price = orderPrice(order);
      if (price == null) continue;
      const look = orderLine(order);
      add(order.id, price, look.color, look.title, order.active ? LineStyle.Solid : LineStyle.Dashed, 2);
    }
  }, [orderKey, props.avgCost, props.barSize, orh1, orh5, props.trailLevel]);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart || !props.command) return;
    if (props.command.type === "fit") chart.timeScale().fitContent();
    if (props.command.type === "in" || props.command.type === "out") {
      const range = chart.timeScale().getVisibleLogicalRange();
      if (!range) return;
      const span = range.to - range.from;
      const mid = (range.to + range.from) / 2;
      const next = props.command.type === "in" ? span * 0.8 : span * 1.25;
      chart.timeScale().setVisibleLogicalRange({ from: mid - next / 2, to: mid + next / 2 });
    }
    if (props.command.type === "hline" && cross.current && candleRef.current) {
      candleRef.current.createPriceLine({ price: cross.current, color: "#566174", lineStyle: LineStyle.Dotted, lineWidth: 1, title: "" });
    }
  }, [props.command]);

  function priceAt(event: React.PointerEvent): number | null {
    const plot = plotRef.current;
    const candles = candleRef.current;
    if (!plot || !candles) return null;
    return candles.coordinateToPrice(event.clientY - plot.getBoundingClientRect().top);
  }

  function hitOrder(event: React.PointerEvent): { id: string; price: number } | null {
    const plot = plotRef.current;
    const candles = candleRef.current;
    if (!plot || !candles) return null;
    const y = event.clientY - plot.getBoundingClientRect().top;
    let best: { id: string; price: number; distance: number } | null = null;
    for (const order of props.orders) {
      const price = orderPrice(order);
      if (price == null) continue;
      const lineY = candles.priceToCoordinate(price);
      if (lineY == null) continue;
      const distance = Math.abs(lineY - y);
      if (distance <= 8 && (!best || distance < best.distance)) best = { id: order.id, price, distance };
    }
    return best ? { id: best.id, price: best.price } : null;
  }

  function onPointerDown(event: React.PointerEvent) {
    props.onFocus();
    if (props.armed === "trim") {
      const price = priceAt(event);
      if (price && price > 0) props.onTrimClick(roundPx(price));
      return;
    }
    if (props.armed === "move") {
      const stop = props.orders.find((order) => order.side === "SELL" && order.type === "STP" && order.active);
      const price = priceAt(event);
      if (stop && price) {
        drag.current = { id: stop.id, origin: stop.stopPrice ?? price, price };
        event.currentTarget.setPointerCapture(event.pointerId);
        event.preventDefault();
        event.stopPropagation();
      }
      return;
    }
    const hit = hitOrder(event);
    if (!hit) return;
    drag.current = { id: hit.id, origin: hit.price, price: hit.price };
    event.currentTarget.setPointerCapture(event.pointerId);
    event.preventDefault();
    event.stopPropagation();
  }

  function onPointerMove(event: React.PointerEvent) {
    const plot = plotRef.current;
    if (plot && !drag.current && !props.armed) plot.style.cursor = hitOrder(event) ? "ns-resize" : hover?.bucket ? "pointer" : "";
    if (!drag.current) return;
    const price = priceAt(event);
    if (price == null) return;
    drag.current.price = price;
    lines.current.get(drag.current.id)?.applyOptions({ price, title: px(roundPx(price)) });
  }

  function onPointerUp() {
    const current = drag.current;
    drag.current = null;
    if (!current) return;
    lines.current.get(current.id)?.applyOptions({ price: current.origin });
    if (Math.abs(current.price - current.origin) < 0.005) {
      props.onDisarm();
      return;
    }
    props.onModify(current.id, roundPx(current.price));
  }

  const shownBar = hover?.bar ?? props.bars[props.bars.length - 1];
  const prevBar = shownBar ? props.bars[props.bars.findIndex((bar) => bar.time === shownBar.time) - 1] : undefined;
  const change = shownBar && prevBar ? (shownBar.close / prevBar.close - 1) * 100 : null;
  const hoverIndex = hover ? props.bars.findIndex((bar) => bar.time === hover.bar.time) : -1;
  const overlayAt = (points: Point[]) => {
    if (hoverIndex < 0) return points[points.length - 1]?.value;
    const time = props.bars[hoverIndex].time;
    return points.find((point) => point.time === time)?.value;
  };
  const newsCount = useMemo(() => [...buckets.values()].reduce((sum, bucket) => sum + bucket.items.length, 0), [buckets]);

  return (
    <section className={`pane ${props.focused ? "focused" : ""}`} onPointerDown={props.onFocus}>
      <header className="pane-head" onDoubleClick={(event) => event.target === event.currentTarget && props.onMaximize()}>
        <TimeframeMenu
          barSize={props.barSize}
          range={props.range}
          ext={props.ext}
          barSizes={props.barSizes}
          ranges={props.ranges}
          onPick={props.onRange}
        />
        {shownBar ? (
          <div className="ohlc num">
            <span>O <b>{px(shownBar.open)}</b></span>
            <span>H <b>{px(shownBar.high)}</b></span>
            <span>L <b>{px(shownBar.low)}</b></span>
            <span>C <b className={shownBar.close >= shownBar.open ? "up" : "down"}>{px(shownBar.close)}</b></span>
            {change != null ? <span className={change >= 0 ? "up" : "down"}>{change >= 0 ? "+" : ""}{change.toFixed(2)}%</span> : null}
            <span className="hide-sm">V <b>{compact(shownBar.volume)}</b></span>
          </div>
        ) : null}
        <div className="legend">
          {computed.map((overlay) => {
            const value = overlayAt(overlay.points);
            return (
              <span key={overlay.key}>
                <i style={{ background: overlay.color }} />
                {overlay.label} <span className="num">{value == null ? "—" : px(value)}</span>
              </span>
            );
          })}
        </div>
        <span className="spacer" />
        {props.error ? <span className="pane-error" title={props.error}>{props.error}</span> : null}
        <NewsMenu mode={props.newsMode} count={newsCount} total={props.news.length} onMode={props.onNewsMode} />
        <button className="icon-btn sm" onClick={props.onMaximize} title={props.maximized ? "Back to two charts" : "Only this chart"} aria-label="Maximize chart">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
            {props.maximized ? <path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5" /> : <path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" />}
          </svg>
        </button>
      </header>
      <div className="plot-wrap">
        <div
          className={`plot ${props.armed ? "armed" : ""}`}
          ref={plotRef}
          onPointerDownCapture={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={onPointerUp}
          onPointerLeave={() => setHover(null)}
        />
        {props.bars.length === 0 ? (
          <div className="plot-empty">{props.error ? props.error : `Loading ${props.symbol} · ${props.barSize}…`}</div>
        ) : null}
        {hover?.bucket ? <NewsTip hover={hover} bucket={hover.bucket} details={props.details} width={plotRef.current?.clientWidth ?? 0} /> : null}
      </div>
    </section>
  );
}

function NewsTip(props: { hover: NonNullable<Hover>; bucket: Bucket; details: Map<string, NewsDetail>; width: number }) {
  const { bucket } = props;
  const items = bucket.items.slice(0, 5);
  const left = props.hover.x + 340 > props.width ? Math.max(8, props.hover.x - 336) : props.hover.x + 16;
  const lead = props.details.get(items[0].id);
  return (
    <div className="chart-tip" style={{ left, top: Math.max(8, props.hover.y - 40) }}>
      <div className="tip-head">
        <span>{bucket.items.length} {bucket.items.length === 1 ? "story" : "stories"}</span>
        <span className="tip-counts">
          {bucket.positive ? <span className="up">▲ {bucket.positive}</span> : null}
          {bucket.negative ? <span className="down">▼ {bucket.negative}</span> : null}
          {bucket.neutral ? <span className="flat">● {bucket.neutral}</span> : null}
          {bucket.unscored ? <span className="faint">○ {bucket.unscored}</span> : null}
        </span>
      </div>
      <ul>
        {items.map((item) => (
          <li key={item.id}>
            <i style={{ background: SENTIMENT_COLOR[item.sentiment ?? "none"] }} />
            <div>
              <span className="tip-meta">{newsTime(item.time)} · {item.publisher}</span>
              <span className="tip-title">{item.title}</span>
            </div>
          </li>
        ))}
      </ul>
      {lead?.reason ? (
        <p className="tip-reason">
          <b>Massive on the latest story</b>
          {lead.reason}
        </p>
      ) : null}
      <div className="tip-foot">Click the bar to read {bucket.items.length > 5 ? `all ${bucket.items.length}` : "them"}</div>
    </div>
  );
}

const MODES: { mode: NewsMode; label: string; hint: string }[] = [
  { mode: "all", label: "All news", hint: "Every story Massive tags" },
  { mode: "positive", label: "Positive only", hint: "Massive scored positive" },
  { mode: "negative", label: "Negative only", hint: "Massive scored negative" },
  { mode: "off", label: "Hide markers", hint: "N toggles on the focused chart" },
];

function NewsMenu(props: { mode: NewsMode; count: number; total: number; onMode: (mode: NewsMode) => void }) {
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
  const on = props.mode !== "off";
  const label = props.mode === "positive" ? "Positive" : props.mode === "negative" ? "Negative" : "News";
  return (
    <div className="news-menu" ref={box}>
      <button
        className={`chip-toggle ${on ? `on ${props.mode}` : ""}`}
        onClick={() => setOpen((value) => !value)}
        aria-haspopup="menu"
        aria-expanded={open}
        title="News markers"
      >
        <span className="dot-news" /> {on ? label : "News off"}
        {on && props.count ? <span className="faint"> {props.count}</span> : null}
        <svg width="9" height="9" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" aria-hidden="true">
          <path d="m6 9 6 6 6-6" />
        </svg>
      </button>
      {open ? (
        <ul className="menu" role="menu">
          {MODES.map((item) => (
            <li key={item.mode}>
              <button
                role="menuitemradio"
                aria-checked={props.mode === item.mode}
                className={props.mode === item.mode ? "on" : ""}
                onClick={() => {
                  props.onMode(item.mode);
                  setOpen(false);
                }}
              >
                <span className={`menu-dot ${item.mode}`} />
                <span>
                  {item.label}
                  <small>{item.hint}</small>
                </span>
                {props.mode === item.mode ? <span className="check">✓</span> : null}
              </button>
            </li>
          ))}
          <li className="menu-foot">{props.total} stories in the last year</li>
        </ul>
      ) : null}
    </div>
  );
}

const SESSION = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", hour: "numeric", minute: "numeric", hourCycle: "h23" });

function inSession(stamp: number): boolean {
  const [hour, minute] = SESSION.format(new Date(stamp * 1000)).split(":").map(Number);
  const minutes = hour * 60 + minute;
  return minutes >= 570 && minutes < 960;
}

const SHORT: Record<string, string> = {
  "1 min": "1m",
  "3 min": "3m",
  "5 min": "5m",
  "15 min": "15m",
  "30 min": "30m",
  "1 hour": "1h",
  "4 hour": "4h",
  "12 hour": "12h",
  "1 day": "D",
  "1 week": "W",
  "1 month": "M",
};

const PRESETS: { label: string; barSize: string; range: string; hint: string }[] = [
  { label: "1m", barSize: "1 min", range: "session", hint: "Today" },
  { label: "5m", barSize: "5 min", range: "5D", hint: "5 days" },
  { label: "15m", barSize: "15 min", range: "15D", hint: "15 days" },
  { label: "1h", barSize: "1 hour", range: "1M", hint: "1 month" },
  { label: "D", barSize: "1 day", range: "1Y", hint: "1 year" },
  { label: "W", barSize: "1 week", range: "4Y", hint: "4 years" },
  { label: "M", barSize: "1 month", range: "5Y", hint: "5 years" },
];

function TimeframeMenu(props: {
  barSize: string;
  range: string;
  ext: boolean;
  barSizes: string[];
  ranges: string[];
  onPick: (barSize: string, range: string, ext?: boolean) => void;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const intraday = !DAILY.includes(props.barSize);
  useEffect(() => {
    if (!open) return;
    const close = (event: PointerEvent) => {
      if (!box.current?.contains(event.target as Node)) setOpen(false);
    };
    const escape = (event: KeyboardEvent) => event.key === "Escape" && setOpen(false);
    window.addEventListener("pointerdown", close);
    window.addEventListener("keydown", escape);
    return () => {
      window.removeEventListener("pointerdown", close);
      window.removeEventListener("keydown", escape);
    };
  }, [open]);

  return (
    <div className="tf" ref={box}>
      <button className={`tf-button ${open ? "open" : ""}`} onClick={() => setOpen((value) => !value)} aria-haspopup="menu" aria-expanded={open}>
        <b>{SHORT[props.barSize] ?? props.barSize}</b>
        <span className="faint">· {props.range}</span>
        {intraday && props.ext ? <span className="ext-badge">EXT</span> : null}
        <svg width="9" height="9" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" aria-hidden="true">
          <path d="m6 9 6 6 6-6" />
        </svg>
      </button>
      {open ? (
        <div className="tf-menu" role="menu">
          <div className="tf-presets">
            {PRESETS.map((preset) => {
              const on = preset.barSize === props.barSize && preset.range === props.range;
              return (
                <button
                  key={preset.label}
                  className={on ? "on" : ""}
                  onClick={() => {
                    props.onPick(preset.barSize, preset.range);
                    setOpen(false);
                  }}
                >
                  <b>{preset.label}</b>
                  <small>{preset.hint}</small>
                </button>
              );
            })}
          </div>
          <div className="tf-custom">
            <label className="field">
              <span>Bars</span>
              <select value={props.barSize} onChange={(event) => props.onPick(event.target.value, props.range)}>
                {props.barSizes.map((size) => (
                  <option key={size}>{size}</option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>Range</span>
              <select value={props.range} onChange={(event) => props.onPick(props.barSize, event.target.value)}>
                {props.ranges.map((range) => (
                  <option key={range}>{range}</option>
                ))}
              </select>
            </label>
          </div>
          <label className={`toggle tf-ext ${intraday ? "" : "disabled"}`}>
            <input
              type="checkbox"
              checked={props.ext}
              disabled={!intraday}
              onChange={(event) => props.onPick(props.barSize, props.range, event.target.checked)}
            />
            <span>
              Extended hours
              <small>{intraday ? "Pre- and post-market bars, drawn dimmed" : "Intraday bars only"}</small>
            </span>
          </label>
          <div className="menu-foot">F1 – F7 also switch the focused chart</div>
        </div>
      ) : null}
    </div>
  );
}
