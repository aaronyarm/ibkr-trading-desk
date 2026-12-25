import { useEffect, useMemo, useRef, useState } from "react";
import {
  ColorType,
  CrosshairMode,
  LineStyle,
  MismatchDirection,
  createChart,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { anchoredVwap, donchian, ema, keltner, sma, volumeSma, vwap } from "./indicators";
import { LinkChip, OverlayMenu, RS_COLOR, StudiesMenu, studyShow, levelInk, type LevelColors, type Studies, rsLeads, rsLine, tradeMarkers, type OverlayKey } from "./chartExtras";
import { SENTIMENT_COLOR, barDays, bucketNews, bucketTone, matchBar, newsTime, type Bucket } from "./news";
import type { Bar, ChartMark, Drawing, Levels, NewsBrief, NewsDetail, PriceAlert, WorkingOrder } from "./types";
import { onCross, publishCross } from "./bus";
import { barCloseAt, formatCountdown } from "./countdown";
import { chartDrawn, forgetChart } from "./chartTiming";
import type { NewsMode } from "./layout";
import { compact, orderPrice, px, roundPx } from "./format";
import { C, useTheme } from "./theme";

type Command = { id: number; type: "fit" | "in" | "out" | "hline" } | null;
type Point = { time: number; value: number };
type Overlay = { key: string; label: string; color: string; calc: (bars: Bar[]) => Point[] };
export type Goto = { id: number; time: number } | null;

const VOL_MA = 50;
// Half the height of the live price label, so the countdown sits directly under it.
const COUNT_GAP = 9;
const DAILY = ["1 day", "1 week", "1 month"];
const HOLD_MS = 2500;
// Daily bars are stamped at midnight UTC of their session date.
const DAY_LABEL = new Intl.DateTimeFormat("en-US", { timeZone: "UTC", month: "short", day: "numeric" });
// Intraday bars carry real UTC instants; the axis and crosshair show them in New York time.
const NY_CLOCK = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const NY_DAY = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", month: "short", day: "numeric" });
const NY_FULL = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York", weekday: "short", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
const UTC_FULL = new Intl.DateTimeFormat("en-US", { timeZone: "UTC", weekday: "short", year: "2-digit", month: "short", day: "numeric" });
const MONTH = (zone: string) => new Intl.DateTimeFormat("en-US", { timeZone: zone, month: "short" });
const YEAR = (zone: string) => new Intl.DateTimeFormat("en-US", { timeZone: zone, year: "numeric" });
const NY_MONTH = MONTH("America/New_York");
const UTC_MONTH = MONTH("UTC");
const NY_YEAR = YEAR("America/New_York");
const UTC_YEAR = YEAR("UTC");

function stampOf(time: Time): number {
  if (typeof time === "number") return time;
  if (typeof time === "string") return Date.parse(`${time}T00:00:00Z`) / 1000;
  return Date.UTC(time.year, time.month - 1, time.day) / 1000;
}

/** Axis label. Daily bars sit at midnight UTC of their session date, so they read in UTC; intraday in New York. */
export function tickLabel(time: Time, type: number, daily: boolean): string {
  const date = new Date(stampOf(time) * 1000);
  // lightweight-charts TickMarkType: 0 year, 1 month, 2 day of month, 3 time, 4 time with seconds.
  if (type === 0) return (daily ? UTC_YEAR : NY_YEAR).format(date);
  if (type === 1) return (daily ? UTC_MONTH : NY_MONTH).format(date);
  if (type === 2) return daily ? DAY_LABEL.format(date) : NY_DAY.format(date);
  return daily ? DAY_LABEL.format(date) : NY_CLOCK.format(date);
}

export function crossLabel(time: Time, daily: boolean): string {
  const date = new Date(stampOf(time) * 1000);
  return daily ? UTC_FULL.format(date) : `${NY_FULL.format(date)} ET`;
}

function overlaysFor(barSize: string): Overlay[] {
  if (DAILY.includes(barSize)) {
    return [
      { key: "e10", label: "E10", color: C.accent, calc: (bars) => ema(bars, 10) },
      { key: "e20", label: "E20", color: C.orh, calc: (bars) => ema(bars, 20) },
      { key: "s50", label: "S50", color: C.stop, calc: (bars) => sma(bars, 50) },
    ];
  }
  return [
    { key: "e9", label: "E9", color: C.accent, calc: (bars) => ema(bars, 9) },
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
  popout?: boolean;
  onPopOut?: () => void;
  armed: "trim" | "move" | "trend" | "alert" | "avwap" | null;
  drawings: Drawing[];
  onDrawing: (message: Record<string, unknown>) => void;
  onArmTrend: () => void;
  command: Command;
  goto: Goto;
  onFocus: () => void;
  onRange: (barSize: string, range: string, ext?: boolean) => void;
  onModify: (orderId: string, price: number, onRefused: () => void) => void;
  onTrimClick: (price: number) => void;
  onDisarm: () => void;
  onNewsMode: (mode: NewsMode) => void;
  onMaximize: () => void;
  onNewsHover: (ids: string[]) => void;
  onNewsOpen: (bucket: Bucket, label: string) => void;
  barSizes: string[];
  ranges: string[];
  levels: Levels | null;
  marks: ChartMark[];
  benchmark: [number, number][];
  overlays: OverlayKey[];
  onOverlays: (next: OverlayKey[]) => void;
  levelColors: Partial<LevelColors>;
  onLevelColors: (next: Partial<LevelColors>) => void;
  studies: Studies;
  onStudies: (next: Studies) => void;
  // Avg cost minus stop for the open position, so the measure tool can show R.
  riskPerShare: number | null;
  alerts: PriceAlert[];
  link: string;
  onLink: (link: string) => void;
  onArmAlert: () => void;
  onArmAvwap: () => void;
  onAlertClick: (price: number) => void;
  onAlertDelete: (id: number) => void;
  // Last trade from the live quote. Daily bars hold regular hours only, so outside them this shows as a Pre/Post line.
  extPrice: number | null;
};

type MeasurePoint = { x: number; y: number; price: number; logical: number };

type Hover = { bar: Bar; bucket: Bucket | null; x: number; y: number } | null;

function orderLine(order: WorkingOrder): { color: string; title: string } {
  if (order.side === "BUY" && order.type.startsWith("STP")) return { color: C.orh, title: "Buy stop" };
  if (order.type.startsWith("STP")) return { color: C.stop, title: order.active ? "Stop" : "Stop · waits" };
  return { color: order.side === "BUY" ? C.up : C.accent, title: `${order.side === "BUY" ? "Buy" : "Sell"} limit` };
}

export function ChartPane(props: Props) {
  const theme = useTheme();
  const ink = useMemo(() => levelInk(props.levelColors, theme), [props.levelColors, theme]);
  const plotRef = useRef<HTMLDivElement>(null);
  // Runs before the bars effect below, so an old wait is gone before this mount's first draw.
  useEffect(() => forgetChart(props.paneId), [props.paneId]);
  const chartRef = useRef<IChartApi | null>(null);
  const candleRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volumeRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  const volMaRef = useRef<ISeriesApi<"Line"> | null>(null);
  const rsRef = useRef<ISeriesApi<"Line"> | null>(null);
  const bandRef = useRef<Map<string, ISeriesApi<"Line">>>(new Map());
  const avwapSeries = useRef<Map<string, ISeriesApi<"Line">>>(new Map());
  const [autoOff, setAutoOff] = useState(false);
  // The header may wrap to a second row. Its height only grows while the pane keeps its width:
  // hover readouts change length, and a header that shrank back would move the chart under the
  // mouse, end the hover, grow again, and flicker.
  const headRef = useRef<HTMLElement>(null);
  const headTallest = useRef(0);
  // Readouts get fixed widths sized for the longest price on the chart, so hovering bars with
  // shorter or longer numbers never changes the header's width.
  // A tick only changes the forming bar. Work over the whole history is keyed to when a bar is added or
  // the history replaced (timesKey), and the forming bar is folded in on its own.
  const barsRef = useRef(props.bars);
  barsRef.current = props.bars;
  const formingBar = props.bars[props.bars.length - 1];
  const timesKey = `${props.symbol}|${props.barSize}|${props.bars.length}|${props.bars[0]?.time ?? 0}|${formingBar?.time ?? 0}`;
  const historyCh = useMemo(
    () => Math.max(4, ...barsRef.current.slice(0, -1).map((bar) => px(bar.high).length)),
    [timesKey], // eslint-disable-line react-hooks/exhaustive-deps
  );
  const priceCh = Math.max(historyCh, formingBar ? px(formingBar.high).length : 0);
  useEffect(() => {
    const head = headRef.current;
    if (!head) return;
    let width = 0;
    const observer = new ResizeObserver(() => {
      const box = head.getBoundingClientRect();
      if (Math.abs(box.width - width) > 1) {
        width = box.width;
        headTallest.current = 0;
        head.style.minHeight = "";
      }
      // Round up: a fractional height floored to the minimum would still shrink by a pixel.
      const natural = Math.ceil(box.height);
      if (natural > headTallest.current) {
        headTallest.current = natural;
        head.style.minHeight = `${natural}px`;
      }
    });
    observer.observe(head);
    return () => observer.disconnect();
  }, []);
  const [measure, setMeasure] = useState<{ a: MeasurePoint; b: MeasurePoint } | null>(null);
  const measuring = useRef(false);
  const overlayRef = useRef<Map<string, ISeriesApi<"Line">>>(new Map());
  const lines = useRef<Map<string, IPriceLine>>(new Map());
  const trendSeries = useRef<Map<string, ISeriesApi<"Line">>>(new Map());
  const draftTrend = useRef<ISeriesApi<"Line"> | null>(null);
  const trendStart = useRef<{ time: number; price: number } | null>(null);
  const drafting = useRef(false);
  const draftKey = useRef("");
  const drawingsRef = useRef(props.drawings);
  drawingsRef.current = props.drawings;
  const cross = useRef<number | null>(null);
  const drag = useRef<{ id: string; origin: number; price: number } | null>(null);
  // A dropped line stays where it was dropped until the book confirms it, so it does not flick back.
  const held = useRef(new Map<string, { price: number; until: number }>());
  const [heldTick, setHeldTick] = useState(0);
  const signature = useRef("");
  const paintedSessions = useRef("");
  const shown = useRef(0);
  const settledRef = useRef<Bar | undefined>(undefined);
  const [hover, setHover] = useState<Hover>(null);
  const [flash, setFlash] = useState<number | null>(null);
  const overlays = useMemo(() => overlaysFor(props.barSize), [props.barSize, theme]);
  const intraday = !DAILY.includes(props.barSize);

  const drawingKey = useMemo(
    () => props.drawings.map((item) => `${item.id}:${item.p1}:${item.p2}:${item.t1}:${item.t2}:${item.barSize}`).join("|"),
    [props.drawings],
  );
  const orderKey = useMemo(
    () => props.orders.map((order) => `${order.id}:${order.type}:${orderPrice(order)}:${order.active}`).join("|"),
    [props.orders],
  );
  const ordersRef = useRef(props.orders);
  ordersRef.current = props.orders;

  // Bars by time for the crosshair legend, buckets of news by bar for markers and tooltips.
  const byTime = useMemo(
    () => new Map(barsRef.current.map((bar) => [bar.time, bar])),
    [timesKey], // eslint-disable-line react-hooks/exhaustive-deps
  );
  // The forming bar's values move every tick; the legend must show them.
  if (formingBar) byTime.set(formingBar.time, formingBar);
  const buckets = useMemo(
    () => {
      if (props.newsMode === "off") return new Map<number, Bucket>();
      const shown = props.newsMode === "all" ? props.news : props.news.filter((item) => item.sentiment === props.newsMode);
      return bucketNews(barsRef.current, shown, props.barSize);
    },
    [timesKey, props.news, props.barSize, props.newsMode], // eslint-disable-line react-hooks/exhaustive-deps
  );
  const barLabel = (time: number) => (intraday ? newsTime(time) : DAY_LABEL.format(new Date(time * 1000)));
  const days = useMemo(() => barDays(barsRef.current, props.barSize), [timesKey, props.barSize]); // eslint-disable-line react-hooks/exhaustive-deps
  const live = useRef({
    byTime, buckets, armed: props.armed, onNewsOpen: props.onNewsOpen, onNewsHover: props.onNewsHover, barLabel,
    bars: props.bars, days, paneId: props.paneId, barSize: props.barSize, onDrawing: props.onDrawing, onDisarm: props.onDisarm,
  });
  live.current = {
    byTime, buckets, armed: props.armed, onNewsOpen: props.onNewsOpen, onNewsHover: props.onNewsHover, barLabel,
    bars: props.bars, days, paneId: props.paneId, barSize: props.barSize, onDrawing: props.onDrawing, onDisarm: props.onDisarm,
  };

  useEffect(() => {
    const el = plotRef.current;
    if (!el) return;
    const chart = createChart(el, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: C.bg }, textColor: C.text, fontFamily: "Inter, system-ui, sans-serif", fontSize: 11 },
      grid: { vertLines: { color: C.grid }, horzLines: { color: C.grid } },
      rightPriceScale: { borderColor: C.border, scaleMargins: { top: 0.1, bottom: 0.2 } },
      timeScale: {
        borderColor: C.border,
        timeVisible: !DAILY.includes(props.barSize),
        secondsVisible: false,
        rightOffset: 4,
        tickMarkFormatter: (time: Time, type: number) => tickLabel(time, type, DAILY.includes(live.current.barSize)),
      },
      localization: { timeFormatter: (time: Time) => crossLabel(time, DAILY.includes(live.current.barSize)) },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: C.cross, labelBackgroundColor: C.crossLabel },
        horzLine: { color: C.cross, labelBackgroundColor: C.crossLabel },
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
    // Average volume over the last 50 bars, on the volume scale: on a daily chart, the 50-day average.
    const volMa = chart.addLineSeries({
      color: C.volMa,
      lineWidth: 1,
      priceScaleId: "vol",
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });
    // Relative strength vs SPY on its own hidden scale, in the lower part of the price area.
    const rs = chart.addLineSeries({
      color: RS_COLOR,
      lineWidth: 1,
      priceScaleId: "rs",
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });
    // A narrow band just above the volume, so the line reads as a trend without covering the candles.
    const band = (key: string, color: string) =>
      bandRef.current.set(
        key,
        chart.addLineSeries({ color, lineWidth: 1, lineStyle: LineStyle.Dashed, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false }),
      );
    band("dcU", C.channel);
    band("dcL", C.channel);
    band("kcU", C.keltner);
    band("kcL", C.keltner);
    chart.priceScale("rs").applyOptions({ scaleMargins: { top: 0.7, bottom: 0.17 }, visible: false });
    overlayRef.current = new Map(
      overlays.map((overlay) => [
        overlay.key,
        chart.addLineSeries({ color: overlay.color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false }),
      ]),
    );
    const draft = chart.addLineSeries({
      color: C.accent,
      lineWidth: 2,
      lineStyle: LineStyle.Dashed,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
      // A line being drawn must not move the price scale, or the price under the mouse moves,
      // the line follows it, the scale moves again, and the page locks up.
      autoscaleInfoProvider: () => null,
    });
    draftTrend.current = draft;
    chart.subscribeCrosshairMove((param) => {
      cross.current = param.point ? candles.coordinateToPrice(param.point.y) : null;
      const time = typeof param.time === "number" ? param.time : null;
      const bar = time == null ? undefined : live.current.byTime.get(time);
      // Only the chart under the mouse speaks; the others follow.
      if (param.sourceEvent) {
        const daily = DAILY.includes(live.current.barSize);
        if (param.point && time != null && cross.current != null) {
          publishCross({ from: live.current.paneId, time, price: cross.current, daily });
        } else {
          publishCross({ from: live.current.paneId, time: null, price: null, daily });
        }
      }
      const start = trendStart.current;
      if (start && time != null && cross.current != null && time !== start.time) {
        // setData fires another crosshair move on this chart. Redraw only when the end point
        // really moved, and never from inside our own redraw, or the two call each other forever.
        const key = `${start.time}|${start.price}|${time}|${cross.current}`;
        if (!drafting.current && key !== draftKey.current) {
          draftKey.current = key;
          drafting.current = true;
          try {
            draft.setData(
              [
                { time: start.time as UTCTimestamp, value: start.price },
                { time: time as UTCTimestamp, value: cross.current },
              ].sort((a, b) => (a.time as number) - (b.time as number)),
            );
          } finally {
            drafting.current = false;
          }
        }
      }
      if (!param.point || !bar) {
        setHover(null);
        return;
      }
      const bucket = live.current.buckets.get(bar.time) ?? null;
      setHover({ bar, bucket, x: param.point.x, y: param.point.y });
      if (bucket) live.current.onNewsHover(bucket.items.slice(0, 5).map((item) => item.id));
    });
    chart.subscribeClick((param) => {
      if (live.current.armed === "trend" && typeof param.time === "number" && param.point) {
        const price = candles.coordinateToPrice(param.point.y);
        if (price == null) return;
        const start = trendStart.current;
        if (!start) {
          trendStart.current = { time: param.time, price };
          return;
        }
        if (start.time !== param.time) {
          live.current.onDrawing({
            op: "add",
            kind: "trend",
            barSize: live.current.barSize,
            t1: start.time,
            p1: start.price,
            t2: param.time,
            p2: price,
          });
        }
        trendStart.current = null;
        draft.setData([]);
        live.current.onDisarm();
        return;
      }
      if (live.current.armed === "avwap" && typeof param.time === "number") {
        const bar = param.seriesData.get(candles) as { close?: number } | undefined;
        if (bar?.close) live.current.onDrawing({ op: "add", kind: "avwap", barSize: live.current.barSize, t1: param.time, p1: bar.close });
        live.current.onDisarm();
        return;
      }
      if (live.current.armed || typeof param.time !== "number") return;
      const bucket = live.current.buckets.get(param.time);
      if (bucket) live.current.onNewsOpen(bucket, `${bucket.items.length} on ${live.current.barLabel(bucket.time)}`);
    });
    chartRef.current = chart;
    candleRef.current = candles;
    volumeRef.current = volume;
    volMaRef.current = volMa;
    rsRef.current = rs;
    setAutoOff(false);
    signature.current = "";
    return () => {
      chart.remove();
      trendSeries.current.clear();
      draftTrend.current = null;
      trendStart.current = null;
      chartRef.current = null;
      candleRef.current = null;
      volumeRef.current = null;
      volMaRef.current = null;
      rsRef.current = null;
      bandRef.current.clear();
      avwapSeries.current.clear();
      overlayRef.current.clear();
      lines.current.clear();
    };
  }, [props.barSize, overlays]);

  const computed = useMemo(
    () => overlays.map((overlay) => ({ ...overlay, points: overlay.calc(props.bars) })),
    [overlays, props.bars],
  );
  const volAvg = useMemo(() => volumeSma(props.bars, VOL_MA), [props.bars]);
  const studyKey = JSON.stringify(props.studies);
  // Fewer labels may fit on one row again: let the header find its height afresh.
  useEffect(() => {
    const head = headRef.current;
    if (!head) return;
    headTallest.current = 0;
    head.style.minHeight = "";
  }, [studyKey]);
  useEffect(() => {
    for (const [key, series] of overlayRef.current) series.applyOptions({ visible: studyShow(props.studies, key).line });
    volMaRef.current?.applyOptions({ visible: studyShow(props.studies, "volma").line });
  }, [studyKey, props.barSize, theme]); // eslint-disable-line react-hooks/exhaustive-deps
  // RS of the benchmark against itself is a flat line.
  const showRs = props.barSize === "1 day" && props.overlays.includes("rs") && props.symbol !== "SPY";
  const rsPoints = useMemo(() => (showRs ? rsLine(props.bars, props.benchmark) : []), [showRs, props.bars, props.benchmark]);
  // Leads on settled bars change only when a bar is added; on a tick only the forming bar is rechecked.
  const rsPointsRef = useRef(rsPoints);
  rsPointsRef.current = rsPoints;
  const settledLeads = useMemo(
    () => {
      const points = rsPointsRef.current;
      const last = points[points.length - 1]?.time;
      return rsLeads(barsRef.current, points).filter((time) => time !== last);
    },
    [timesKey, showRs, props.benchmark.length, rsPoints.length], // eslint-disable-line react-hooks/exhaustive-deps
  );
  const formingLead = rsPoints.length > 1 ? rsLeads(props.bars, rsPoints, rsPoints.length - 1)[0] ?? null : null;
  const rsDots = useMemo(() => (formingLead == null ? settledLeads : [...settledLeads, formingLead]), [settledLeads, formingLead]);
  useEffect(() => {
    const rs = rsRef.current;
    if (!rs) return;
    rs.setData(rsPoints.map((point) => ({ time: point.time as UTCTimestamp, value: point.value })));
    rs.setMarkers(rsDots.map((time) => ({ time: time as UTCTimestamp, position: "inBar" as const, shape: "circle" as const, color: RS_COLOR, size: 0.5 })));
  }, [rsPoints, rsDots, props.barSize, theme]);

  const showDonchian = props.overlays.includes("donchian");
  const showKeltner = props.overlays.includes("keltner");
  const channels = useMemo(
    () => ({ dc: showDonchian ? donchian(props.bars, 20) : null, kc: showKeltner ? keltner(props.bars) : null }),
    [props.bars, showDonchian, showKeltner],
  );
  useEffect(() => {
    const put = (key: string, points: { time: number; value: number }[] | undefined) =>
      bandRef.current.get(key)?.setData((points ?? []).map((point) => ({ time: point.time as UTCTimestamp, value: point.value })));
    put("dcU", channels.dc?.upper);
    put("dcL", channels.dc?.lower);
    put("kcU", channels.kc?.upper);
    put("kcL", channels.kc?.lower);
  }, [channels, props.barSize, theme]);

  // Anchored VWAPs: one line per anchor, on every timeframe.
  const anchors = props.drawings.filter((item) => item.kind === "avwap" && item.t1 != null);
  const anchorKey = anchors.map((item) => `${item.id}:${item.t1}`).join("|");
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    const wanted = new Set(anchors.map((item) => item.id));
    for (const [id, series] of avwapSeries.current) {
      if (!wanted.has(id)) {
        chart.removeSeries(series);
        avwapSeries.current.delete(id);
      }
    }
    for (const item of anchors) {
      let series = avwapSeries.current.get(item.id);
      if (!series) {
        series = chart.addLineSeries({ color: C.avwap, lineWidth: 2, priceLineVisible: false, lastValueVisible: true, crosshairMarkerVisible: false, title: "AVWAP" });
        avwapSeries.current.set(item.id, series);
      }
      // A daily anchor is stamped at midnight UTC, so an intraday chart starts at that day's first bar.
      series.setData(anchoredVwap(props.bars, item.t1 as number).map((point) => ({ time: point.time as UTCTimestamp, value: point.value })));
    }
  }, [anchorKey, props.bars, props.barSize, theme]); // eslint-disable-line react-hooks/exhaustive-deps
  const volAvgAt = useMemo(() => new Map(volAvg.map((point) => [point.time, point.value])), [volAvg]);

  // Outside the regular session the body draws dimmed, so regular hours stand out, and the wick
  // and border take the session color. Daily and longer bars have no sessions, so no key.
  const sessionKey = intraday ? `${ink.pre}|${ink.post}|${ink.overnight}` : "";
  const candle = (bar: Bar) => {
    const base = { time: bar.time as UTCTimestamp, open: bar.open, high: bar.high, low: bar.low, close: bar.close };
    if (!intraday) return base;
    const kind = sessionOf(bar.time);
    if (kind === "rth") return base;
    const tint = ink[kind];
    return { ...base, color: bar.close >= bar.open ? C.sessionUp : C.sessionDown, borderColor: tint, wickColor: tint };
  };

  useEffect(() => {
    const chart = chartRef.current;
    const candles = candleRef.current;
    if (!chart || !candles) return;
    if (props.bars.length === 0) {
      // Loading a new symbol: wipe the old one so it never shows under the new name.
      candles.setData([]);
      volumeRef.current?.setData([]);
      for (const series of overlayRef.current.values()) series.setData([]);
      signature.current = "";
      shown.current = 0;
      settledRef.current = undefined;
      return;
    }
    const nextSig = `${props.symbol}|${props.barSize}|${props.range}|${props.bars[0]?.time}`;
    const volumeColor = (bar: Bar) => (bar.close >= bar.open ? C.volUp : C.volDown);
    // A new session color repaints every candle but is the same chart, so the zoom stays.
    const recolored = paintedSessions.current !== sessionKey;
    paintedSessions.current = sessionKey;
    const grew = props.bars.length - shown.current;
    // The bar before the newest must be the one already drawn; if not, this is different data.
    const settled = props.bars[props.bars.length - 1 - Math.max(grew, 0) - 1];
    const same = !settled || (settledRef.current?.time === settled.time && settledRef.current?.close === settled.close);
    if (signature.current !== nextSig || recolored || grew < 0 || grew > 1 || !same) {
      candles.setData(props.bars.map(candle));
      volumeRef.current?.setData(props.bars.map((bar) => ({ time: bar.time as UTCTimestamp, value: bar.volume, color: volumeColor(bar) })));
      volMaRef.current?.setData(volAvg.map((point) => ({ time: point.time as UTCTimestamp, value: point.value })));
      for (const overlay of computed) {
        overlayRef.current.get(overlay.key)?.setData(overlay.points.map((point) => ({ time: point.time as UTCTimestamp, value: point.value })));
      }
      if (signature.current !== nextSig) {
        showRecent(chart, props.bars.length);
        chartDrawn(props.paneId, props.symbol, props.barSize, props.range);
      }
      signature.current = nextSig;
      shown.current = props.bars.length;
      settledRef.current = props.bars[props.bars.length - 2];
      return;
    }
    const bar = props.bars[props.bars.length - 1];
    const time = bar.time as UTCTimestamp;
    candles.update(candle(bar));
    volumeRef.current?.update({ time, value: bar.volume, color: volumeColor(bar) });
    const lastAvg = volAvg[volAvg.length - 1];
    if (lastAvg && lastAvg.time === bar.time) volMaRef.current?.update({ time, value: lastAvg.value });
    for (const overlay of computed) {
      const last = overlay.points[overlay.points.length - 1];
      if (last) overlayRef.current.get(overlay.key)?.update({ time: last.time as UTCTimestamp, value: last.value });
    }
    shown.current = props.bars.length;
    settledRef.current = props.bars[props.bars.length - 2];
  }, [props.bars, props.symbol, props.barSize, props.range, computed, volAvg, sessionKey]);

  const lastMark = props.marks[props.marks.length - 1];
  const tradeKey = `${props.overlays.includes("trades")}|${props.marks.length}|${lastMark?.t}|${props.bars.length}|${props.bars[0]?.time}`;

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
    }
    if (props.overlays.includes("trades")) markers.push(...tradeMarkers(props.bars, props.marks, !intraday));
    markers.sort((a, b) => (a.time as number) - (b.time as number));
    candles.setMarkers(markers);
  }, [markerKey, props.barSize, tradeKey, theme]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!measure) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMeasure(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [measure]);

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
      frame = requestAnimationFrame(() => {
        if (chartRef.current) showRecent(chartRef.current, live.current.bars.length);
      });
    });
    return () => cancelAnimationFrame(frame);
  }, [props.fitKey]);

  const levelKey = props.levels ? Object.values(props.levels).join("|") : "";
  const alertLines = props.alerts.filter((alert) => alert.fired == null && alert.symbol === props.symbol && (alert.kind === "above" || alert.kind === "below") && alert.value);
  const alertKey = alertLines.map((alert) => `${alert.id}:${alert.value}`).join("|");
  const orh1 = intraday ? props.openingRange.m1 : null;
  const orh5 = intraday ? props.openingRange.m5 : null;

  useEffect(() => {
    const candles = candleRef.current;
    if (!candles || drag.current) return;
    for (const line of lines.current.values()) candles.removePriceLine(line);
    lines.current.clear();
    // Your own lines (cost, stops, trail, orders) are drawn heavier than the studies and levels behind them.
    const add = (key: string, price: number, color: string, title: string, style = LineStyle.Solid, width: 1 | 2 | 3 = 1) => {
      const hold = held.current.get(key);
      if (hold && (Math.abs(hold.price - price) < 0.005 || Date.now() >= hold.until)) held.current.delete(key);
      else if (hold) price = hold.price;
      lines.current.set(key, candles.createPriceLine({ price, color, title, lineStyle: style, lineWidth: width }));
    };
    if (props.avgCost) add("avg", props.avgCost, C.high52, "Avg", LineStyle.Dashed, 2);
    if (orh1 && props.overlays.includes("orh1")) add("orh1", orh1, C.orh, "ORH 1", LineStyle.Dotted);
    if (orh5 && orh5 !== orh1 && props.overlays.includes("orh5")) add("orh5", orh5, C.orh, "ORH 5", LineStyle.Dotted);
    if (props.trailLevel) add("trail", props.trailLevel, C.stop, "Trail", LineStyle.SparseDotted, 2);
    for (const order of ordersRef.current) {
      const price = orderPrice(order);
      if (price == null) continue;
      const look = orderLine(order);
      // A working sell stop is the line that protects the position: heaviest on the chart.
      const protective = order.side === "SELL" && order.type.startsWith("STP") && order.active;
      add(order.id, price, look.color, look.title, order.active ? LineStyle.Solid : LineStyle.Dashed, protective ? 3 : 2);
    }
    for (const drawing of drawingsRef.current) {
      if (drawing.kind === "h") add(`d:${drawing.id}`, drawing.p1, C.line, "", LineStyle.Dashed, 1);
    }
    for (const alert of alertLines) add(`al:${alert.id}`, alert.value as number, C.alert, alert.kind === "above" ? "Alert ▲" : "Alert ▼", LineStyle.Dashed, 1);
    const lv = props.levels && props.levels.symbol === props.symbol ? props.levels : null;
    if (lv) {
      const on = (key: OverlayKey) => props.overlays.includes(key);
      const level = (key: string, price: number | null, title: string, color = C.level, style = LineStyle.Dotted) => {
        if (price != null && price > 0) add(`lv:${key}`, price, color, title, style, 1);
      };
      if (intraday && on("prev")) {
        level("pdh", lv.prevHigh, "PDH", ink.pdh);
        level("pdl", lv.prevLow, "PDL", ink.pdl);
        level("pdc", lv.prevClose, "PDC", ink.pdc, LineStyle.SparseDotted);
      }
      if (intraday && on("open")) level("open", lv.open, "Open", C.line, LineStyle.SparseDotted);
      if (intraday && on("pm")) {
        level("pmh", lv.pmHigh, "PMH", ink.pmh);
        level("pml", lv.pmLow, "PML", ink.pml);
        level("pmc", lv.pmClose ?? null, "PMC", ink.pmc, LineStyle.SparseDotted);
      }
      if (on("h52")) level("h52", lv.high52w, "52w H", C.high52, LineStyle.LargeDashed);
      if (intraday && on("mid") && lv.dayHigh && lv.dayLow) level("mid", (lv.dayHigh + lv.dayLow) / 2, "Mid", C.line, LineStyle.SparseDotted);
    }
  }, [orderKey, props.avgCost, props.barSize, orh1, orh5, props.trailLevel, drawingKey, heldTick, levelKey, props.overlays, alertKey, theme, ink]); // eslint-disable-line react-hooks/exhaustive-deps

  // Daily, weekly and monthly bars end at the regular close. Outside 9:30-16:00 the latest trade
  // shows as its own line, labelled Pre or Post, the way TradingView does.
  const extLine = useRef<{ series: unknown; line: ReturnType<NonNullable<typeof candleRef.current>["createPriceLine"]> } | null>(null);
  useEffect(() => {
    const candles = candleRef.current;
    const label = !intraday && props.extPrice && props.extPrice > 0 ? extendedLabel(Date.now() / 1000) : null;
    const current = extLine.current;
    if (current && (current.series !== candles || !label)) {
      if (current.series === candles) candles?.removePriceLine(current.line);
      extLine.current = null;
    }
    if (!candles || !label || !props.extPrice) return;
    const options = { price: props.extPrice, color: C.ext, title: label, lineStyle: LineStyle.Dotted, lineWidth: 1 as const, axisLabelVisible: true };
    if (extLine.current) extLine.current.line.applyOptions(options);
    else extLine.current = { series: candles, line: candles.createPriceLine(options) };
  }, [props.extPrice, intraday, props.symbol, props.bars.length, theme]);

  // Trendlines live on the bar size they were drawn on.
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    const wanted = new Map(
      drawingsRef.current
        .filter((item) => item.kind === "trend" && item.barSize === props.barSize && item.t1 != null && item.t2 != null && item.p2 != null)
        .map((item) => [item.id, item]),
    );
    for (const [id, series] of trendSeries.current) {
      if (!wanted.has(id)) {
        chart.removeSeries(series);
        trendSeries.current.delete(id);
      }
    }
    for (const [id, item] of wanted) {
      let series = trendSeries.current.get(id);
      if (!series) {
        series = chart.addLineSeries({
          color: C.accent, lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
          autoscaleInfoProvider: () => null,
        });
        trendSeries.current.set(id, series);
      }
      series.setData([
        { time: item.t1 as UTCTimestamp, value: item.p1 },
        { time: item.t2 as UTCTimestamp, value: item.p2 as number },
      ]);
    }
  }, [drawingKey, props.barSize, props.symbol, theme]);

  // Follow the other chart's crosshair.
  useEffect(
    () =>
      onCross((event) => {
        if (event.from === props.paneId) return;
        const chart = chartRef.current;
        const candles = candleRef.current;
        if (!chart || !candles) return;
        if (event.time == null) {
          chart.clearCrosshairPosition();
          return;
        }
        const target = matchBar(live.current.bars, live.current.days, props.barSize, event.time, event.daily);
        if (target == null) chart.clearCrosshairPosition();
        else chart.setCrosshairPosition(event.price, target as UTCTimestamp, candles);
      }),
    [props.paneId, props.barSize],
  );

  // Time left in the forming bar, in a box under the live price label on the price axis.
  // A frame loop keeps it on the label while the chart scrolls or rescales, and writes to the
  // DOM directly so the pane does not re-render every second.
  const countRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    let frame = 0;
    let shownText = "";
    const draw = () => {
      frame = requestAnimationFrame(draw);
      const box = countRef.current;
      const chart = chartRef.current;
      const candles = candleRef.current;
      // The series' own last bar is what its price label shows, so follow that, not props.
      const bar = candles?.dataByIndex(Number.MAX_SAFE_INTEGER, MismatchDirection.NearestLeft) as
        | { time: number; open: number; close: number }
        | null
        | undefined;
      if (!box) return;
      const now = Date.now() / 1000;
      const end = chart && candles && bar ? barCloseAt(props.barSize, bar.time, now, props.ext) : null;
      const y = end != null && candles && bar ? candles.priceToCoordinate(bar.close) : null;
      const height = plotRef.current?.clientHeight ?? 0;      const width = chart ? chart.priceScale("right").width() : 0;
      if (!bar || end == null || y == null || y < 0 || y > height || width <= 0) {
        if (box.style.display !== "none") box.style.display = "none";
        return;
      }
      const text = formatCountdown(end - now);
      if (text !== shownText) {
        box.textContent = text;
        shownText = text;
      }
      box.style.display = "";
      box.style.width = `${width}px`;
      box.style.transform = `translateY(${Math.round(y + COUNT_GAP)}px)`;
      box.style.background = bar.close >= bar.open ? C.up : C.down;
    };
    frame = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(frame);
  }, [props.barSize, props.ext]);

  // Leaving trend mode drops a half-drawn line.
  useEffect(() => {
    if (props.armed === "trend") return;
    trendStart.current = null;
    draftTrend.current?.setData([]);
  }, [props.armed]);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart || !props.command) return;
    if (props.command.type === "fit") {
      resetView(chart);
      setAutoOff(false);
    }
    if (props.command.type === "in" || props.command.type === "out") {
      const range = chart.timeScale().getVisibleLogicalRange();
      if (!range) return;
      const span = range.to - range.from;
      const mid = (range.to + range.from) / 2;
      const next = props.command.type === "in" ? span * 0.8 : span * 1.25;
      chart.timeScale().setVisibleLogicalRange({ from: mid - next / 2, to: mid + next / 2 });
    }
    if (props.command.type === "hline" && cross.current && cross.current > 0) {
      props.onDrawing({ op: "add", kind: "h", price: roundPx(cross.current) });
    }
  }, [props.command]);

  function priceAt(event: React.PointerEvent): number | null {
    const plot = plotRef.current;
    const candles = candleRef.current;
    if (!plot || !candles) return null;
    return candles.coordinateToPrice(event.clientY - plot.getBoundingClientRect().top);
  }

  function hitOrder(event: React.PointerEvent | React.MouseEvent): { id: string; price: number } | null {
    const plot = plotRef.current;
    const candles = candleRef.current;
    if (!plot || !candles) return null;
    const y = event.clientY - plot.getBoundingClientRect().top;
    let best: { id: string; price: number; distance: number } | null = null;
    const targets = [
      ...props.orders.map((order) => ({ id: order.id, price: orderPrice(order) })),
      ...props.drawings.filter((item) => item.kind === "h").map((item) => ({ id: `d:${item.id}`, price: item.p1 })),
      ...alertLines.map((alert) => ({ id: `al:${alert.id}`, price: alert.value as number })),
    ];
    for (const order of targets) {
      // Hit where the line is drawn, which differs from the book while a drop is held.
      const price = lines.current.get(order.id)?.options().price ?? order.price;
      if (price == null) continue;
      const lineY = candles.priceToCoordinate(price);
      if (lineY == null) continue;
      const distance = Math.abs(lineY - y);
      if (distance <= 8 && (!best || distance < best.distance)) best = { id: order.id, price, distance };
    }
    return best ? { id: best.id, price: best.price } : null;
  }

  function hitAvwap(event: React.MouseEvent): string | null {
    const plot = plotRef.current;
    const chart = chartRef.current;
    if (!plot || !chart) return null;
    const box = plot.getBoundingClientRect();
    const x = event.clientX - box.left;
    const y = event.clientY - box.top;
    const time = chart.timeScale().coordinateToTime(x);
    if (time == null) return null;
    for (const [id, series] of avwapSeries.current) {
      const point = series.data().find((item) => item.time === time) as { value?: number } | undefined;
      const lineY = point?.value != null ? series.priceToCoordinate(point.value) : null;
      if (lineY != null && Math.abs(lineY - y) <= 6) return id;
    }
    return null;
  }

  function hitTrend(event: React.MouseEvent): string | null {
    const plot = plotRef.current;
    const chart = chartRef.current;
    const candles = candleRef.current;
    if (!plot || !chart || !candles) return null;
    const box = plot.getBoundingClientRect();
    const x = event.clientX - box.left;
    const y = event.clientY - box.top;
    for (const item of props.drawings) {
      if (item.kind !== "trend" || item.barSize !== props.barSize || item.t1 == null || item.t2 == null || item.p2 == null) continue;
      const x1 = chart.timeScale().timeToCoordinate(item.t1 as UTCTimestamp);
      const x2 = chart.timeScale().timeToCoordinate(item.t2 as UTCTimestamp);
      const y1 = candles.priceToCoordinate(item.p1);
      const y2 = candles.priceToCoordinate(item.p2);
      if (x1 == null || x2 == null || y1 == null || y2 == null) continue;
      const dx = x2 - x1;
      const dy = y2 - y1;
      const length = dx * dx + dy * dy || 1;
      const t = Math.max(0, Math.min(1, ((x - x1) * dx + (y - y1) * dy) / length));
      const distance = Math.hypot(x - (x1 + t * dx), y - (y1 + t * dy));
      if (distance <= 6) return item.id;
    }
    return null;
  }

  function onDoubleClick(event: React.MouseEvent) {
    const line = hitOrder(event);
    if (line && line.id.startsWith("al:")) {
      props.onAlertDelete(Number(line.id.slice(3)));
      return;
    }
    if (line && line.id.startsWith("d:")) {
      props.onDrawing({ op: "delete", id: line.id.slice(2) });
      return;
    }
    const trend = hitTrend(event);
    if (trend) {
      props.onDrawing({ op: "delete", id: trend });
      return;
    }
    const anchor = hitAvwap(event);
    if (anchor) props.onDrawing({ op: "delete", id: anchor });
  }

  function measurePoint(event: React.PointerEvent): MeasurePoint | null {
    const plot = plotRef.current;
    const candles = candleRef.current;
    const chart = chartRef.current;
    if (!plot || !candles || !chart) return null;
    const box = plot.getBoundingClientRect();
    const x = event.clientX - box.left;
    const y = event.clientY - box.top;
    const price = candles.coordinateToPrice(y);
    const logical = chart.timeScale().coordinateToLogical(x);
    if (price == null || logical == null) return null;
    return { x, y, price, logical };
  }

  function checkAuto() {
    const chart = chartRef.current;
    if (chart) setAutoOff(!chart.priceScale("right").options().autoScale);
  }

  function onPointerDown(event: React.PointerEvent) {
    props.onFocus();
    // Shift+drag measures: price change, percent, bars and R. A plain click clears it.
    if (event.shiftKey && !props.armed) {
      const point = measurePoint(event);
      if (point) {
        measuring.current = true;
        setMeasure({ a: point, b: point });
        event.currentTarget.setPointerCapture(event.pointerId);
        event.preventDefault();
        event.stopPropagation();
      }
      return;
    }
    if (measure) setMeasure(null);
    if (props.armed === "trend") return;
    if (props.armed === "alert") {
      const price = priceAt(event);
      if (price && price > 0) props.onAlertClick(roundPx(price));
      event.preventDefault();
      event.stopPropagation();
      return;
    }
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
    if (!hit || hit.id.startsWith("al:")) return;
    drag.current = { id: hit.id, origin: hit.price, price: hit.price };
    event.currentTarget.setPointerCapture(event.pointerId);
    event.preventDefault();
    event.stopPropagation();
  }

  function onPointerMove(event: React.PointerEvent) {
    if (measuring.current) {
      const point = measurePoint(event);
      if (point) setMeasure((current) => (current ? { ...current, b: point } : current));
      return;
    }
    const plot = plotRef.current;
    if (plot && !drag.current && !props.armed) {
      plot.style.cursor = hitOrder(event) ? "ns-resize" : hitTrend(event) ? "pointer" : hover?.bucket ? "pointer" : "";
    }
    if (!drag.current) return;
    const price = priceAt(event);
    if (price == null) return;
    drag.current.price = price;
    lines.current.get(drag.current.id)?.applyOptions({ price, title: px(roundPx(price)) });
  }

  function onPointerUp() {
    if (measuring.current) {
      measuring.current = false;
      return;
    }
    // Dragging the price axis switches auto-scale off; show the Auto button when it does.
    window.setTimeout(checkAuto, 0);
    const current = drag.current;
    drag.current = null;
    if (!current) return;
    if (Math.abs(current.price - current.origin) < 0.005) {
      lines.current.get(current.id)?.applyOptions({ price: current.origin });
      props.onDisarm();
      return;
    }
    // Hold the drop. A refused or lost move falls back to the book's price after the wait.
    const price = roundPx(current.price);
    held.current.set(current.id, { price, until: Date.now() + HOLD_MS });
    lines.current.get(current.id)?.applyOptions({ price });
    window.setTimeout(() => setHeldTick((tick) => tick + 1), HOLD_MS);
    if (current.id.startsWith("d:")) {
      props.onDrawing({ op: "move", id: current.id.slice(2), price: roundPx(current.price) });
      return;
    }
    props.onModify(current.id, price, () => {
      held.current.delete(current.id);
      setHeldTick((tick) => tick + 1);
    });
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
    // The chart under the mouse takes the chart keys (timeframes, zoom, lines).
    <section className={`pane ${props.focused ? "focused" : ""}`} onPointerDown={props.onFocus} onPointerEnter={props.onFocus}>
      <header ref={headRef} className="pane-head" style={{ ["--price-ch" as string]: priceCh }} onDoubleClick={(event) => event.target === event.currentTarget && props.onMaximize()}>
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
            <span className={`chg ${change == null ? "" : change >= 0 ? "up" : "down"}`}>{change == null ? "—" : `${change >= 0 ? "+" : ""}${change.toFixed(2)}%`}</span>
            <span className="hide-sm">V <b className="vol">{compact(shownBar.volume)}</b></span>
            {studyShow(props.studies, "volma").label ? (
            <span className="hide-sm" title={`Average volume of the last ${VOL_MA} bars`}>
                <i className="vol-ma-key" /> {props.barSize === "1 day" ? "Avg 50d" : `Avg ${VOL_MA}`}{" "}
                <b className="vol">{volAvgAt.get(shownBar.time) != null ? compact(volAvgAt.get(shownBar.time) ?? null) : "—"}</b>
              </span>
            ) : null}
          </div>
        ) : null}
        <div className="legend">
          {computed.filter((overlay) => studyShow(props.studies, overlay.key).label).map((overlay) => {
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
        <div className="pane-tools">
        <LinkChip link={props.link} symbol={props.symbol} onLink={props.onLink} />
        <StudiesMenu studies={props.studies} daily={!intraday} onChange={props.onStudies} />
        <OverlayMenu on={props.overlays} onChange={props.onOverlays} picked={props.levelColors} onColors={props.onLevelColors} />
        <NewsMenu mode={props.newsMode} count={newsCount} total={props.news.length} onMode={props.onNewsMode} />
        <button
          className="icon-btn sm"
          onClick={() => {
            if (chartRef.current) resetView(chartRef.current);
            setAutoOff(false);
          }}
          title="Reset the view: every bar in range, price scale back on auto (Insert)"
          aria-label="Reset chart view"
        >
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M3 12a9 9 0 1 0 3-6.7L3 8M3 3v5h5" />
          </svg>
        </button>
        <button
          className={`icon-btn sm ${props.armed === "avwap" && props.focused ? "on" : ""}`}
          onClick={props.onArmAvwap}
          title="Anchored VWAP: click the bar to anchor it (e.g. the gap day). Double-click the line to remove it."
          aria-label="Anchor a VWAP"
        >
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M12 5a2 2 0 1 0 0-.01M12 7v14M5 12H3a9 9 0 0 0 18 0h-2" />
          </svg>
        </button>
        <button
          className={`icon-btn sm ${props.armed === "alert" && props.focused ? "on" : ""}`}
          onClick={props.onArmAlert}
          title="Set a price alert: click a price on the chart. It goes to Telegram. Double-click an alert line to remove it."
          aria-label="Set a price alert"
        >
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9M10.3 21a1.94 1.94 0 0 0 3.4 0" />
          </svg>
        </button>
        <button
          className={`icon-btn sm ${props.armed === "trend" && props.focused ? "on" : ""}`}
          onClick={props.onArmTrend}
          title="Draw a trendline: click two points (T). Double-click a line to delete it."
          aria-label="Draw a trendline"
        >
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
            <path d="M4 19 20 5M4 19h.01M20 5h.01" />
          </svg>
        </button>
        {props.drawings.length ? (
          <button
            className="icon-btn sm"
            onClick={() => {
              if (window.confirm(`Delete all ${props.drawings.length} lines on ${props.symbol}?`)) props.onDrawing({ op: "clear" });
            }}
            title={`Delete all lines on ${props.symbol}`}
            aria-label="Delete all lines"
          >
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
              <path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13" />
            </svg>
          </button>
        ) : null}
        {props.onPopOut ? (
          <button className="icon-btn sm" onClick={props.onPopOut} title="Open this chart in its own window (for a second monitor)" aria-label="Pop out chart">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
              <path d="M14 4h6v6M20 4l-8 8M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" />
            </svg>
          </button>
        ) : null}
        {props.popout ? null : (
        <button className="icon-btn sm" onClick={props.onMaximize} title={props.maximized ? "Back to two charts" : "Only this chart"} aria-label="Maximize chart">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
            {props.maximized ? <path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5" /> : <path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" />}
          </svg>
        </button>
        )}
        </div>
      </header>
      <div className="plot-wrap">
        <div
          className={`plot ${props.armed ? "armed" : ""}`}
          ref={plotRef}
          onPointerDownCapture={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={onPointerUp}
          onDoubleClick={(event) => {
            onDoubleClick(event);
            window.setTimeout(checkAuto, 0);
          }}
          onPointerLeave={() => {
            setHover(null);
            publishCross({ from: props.paneId, time: null, price: null, daily: !intraday });
          }}
        />
        {props.bars.length === 0 ? (
          <div className="plot-empty">{props.error ? props.error : `Loading ${props.symbol} · ${props.barSize}…`}</div>
        ) : null}
        <div className="bar-countdown num" ref={countRef} style={{ display: "none" }} aria-hidden="true" />
        {measure ? <MeasureBox a={measure.a} b={measure.b} riskPerShare={props.riskPerShare} /> : null}
        {autoOff ? (
          <button
            className="auto-btn"
            title="Price scale is fixed: drag the chart in any direction. Click to fit prices again."
            onClick={() => {
              chartRef.current?.priceScale("right").applyOptions({ autoScale: true });
              setAutoOff(false);
            }}
          >
            Auto
          </button>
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
        <span className="dot-news" /> <span className="chip-text">{on ? label : "News off"}</span>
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

/** Widest a bar gets in the opening view, in pixels: about 50 bars in a quarter pane, 100 in a wide one. */
const OPEN_BAR_PX = 12;
const OPEN_BARS_MIN = 50;
const OPEN_BARS_MAX = 120;

/** The view a chart opens with: the newest bars at a readable width, not the whole range. */
function showRecent(chart: IChartApi, count: number): void {
  const scale = chart.timeScale();
  const width = scale.width();
  const want = width > 0 ? Math.round(width / OPEN_BAR_PX) : 80;
  const bars = Math.min(OPEN_BARS_MAX, Math.max(OPEN_BARS_MIN, want));
  if (count <= bars) {
    scale.fitContent();
    return;
  }
  scale.setVisibleLogicalRange({ from: count - bars - 0.5, to: count - 0.5 + 4 });
}

/** The Reset button and hotkey: every bar in range, price scale on auto. */
function resetView(chart: IChartApi): void {
  chart.priceScale("right").applyOptions({ autoScale: true });
  chart.priceScale("vol").applyOptions({ autoScale: true });
  chart.timeScale().applyOptions({ rightOffset: 4 });
  chart.timeScale().fitContent();
}

const SESSION = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", hour: "numeric", minute: "numeric", hourCycle: "h23" });

const WEEKDAY = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", weekday: "short" });

/** "Pre" before the 9:30 New York open, "Post" after the 16:00 close and at weekends, null in regular hours. */
function extendedLabel(stamp: number): "Pre" | "Post" | null {
  const day = WEEKDAY.format(new Date(stamp * 1000));
  if (day === "Sat" || day === "Sun") return "Post";
  const [hour, minute] = SESSION.format(new Date(stamp * 1000)).split(":").map(Number);
  const minutes = hour * 60 + minute;
  if (minutes < 570) return "Pre";
  if (minutes >= 960) return "Post";
  return null;
}

type SessionKind = "rth" | "pre" | "post" | "overnight";

/** Regular hours 9:30–16:00, premarket 4:00–9:30, after hours 16:00–20:00, otherwise overnight. Weekends are overnight. */
function sessionOf(stamp: number): SessionKind {
  const day = WEEKDAY.format(new Date(stamp * 1000));
  if (day === "Sat" || day === "Sun") return "overnight";
  const [hour, minute] = SESSION.format(new Date(stamp * 1000)).split(":").map(Number);
  const minutes = hour * 60 + minute;
  if (minutes >= 570 && minutes < 960) return "rth";
  if (minutes >= 240 && minutes < 570) return "pre";
  if (minutes >= 960 && minutes < 1200) return "post";
  return "overnight";
}

export const SHORT: Record<string, string> = {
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
  { label: "3m", barSize: "3 min", range: "5D", hint: "5 days" },
  { label: "5m", barSize: "5 min", range: "5D", hint: "5 days" },
  { label: "15m", barSize: "15 min", range: "15D", hint: "15 days" },
  { label: "1h", barSize: "1 hour", range: "1M", hint: "1 month" },
  { label: "4h", barSize: "4 hour", range: "6M", hint: "6 months" },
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

function MeasureBox(props: { a: MeasurePoint; b: MeasurePoint; riskPerShare: number | null }) {
  const { a, b } = props;
  const change = b.price - a.price;
  const percent = a.price ? (change / a.price) * 100 : 0;
  const bars = Math.round(b.logical - a.logical);
  const r = props.riskPerShare && props.riskPerShare > 0 ? change / props.riskPerShare : null;
  const up = change >= 0;
  const sign = up ? "+" : "−";
  return (
    <>
      <div
        className={`measure-box ${up ? "up" : "down"}`}
        style={{ left: Math.min(a.x, b.x), top: Math.min(a.y, b.y), width: Math.abs(b.x - a.x), height: Math.abs(b.y - a.y) }}
      />
      <div className={`measure-label ${up ? "up" : "down"}`} style={{ left: b.x + 10, top: b.y + (up ? -34 : 6) }}>
        <b>
          {sign}
          {Math.abs(change).toFixed(2)} ({sign}
          {Math.abs(percent).toFixed(2)}%)
        </b>
        <span>
          {Math.abs(bars)} {Math.abs(bars) === 1 ? "bar" : "bars"}
          {r != null ? ` · ${r >= 0 ? "+" : "−"}${Math.abs(r).toFixed(2)}R` : ""}
        </span>
      </div>
    </>
  );
}
