import { useEffect, useMemo, useRef } from "react";
import {
  ColorType,
  CrosshairMode,
  LineStyle,
  createChart,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type UTCTimestamp,
} from "lightweight-charts";
import { ema, sma, vwap } from "./indicators";
import type { Bar, WorkingOrder } from "./types";
import { orderPrice, px, roundPx } from "./format";

type Command = { id: number; type: "fit" | "in" | "out" | "hline" } | null;
type Point = { time: number; value: number };
type Overlay = { key: string; label: string; color: string; calc: (bars: Bar[]) => Point[] };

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
  orders: WorkingOrder[];
  avgCost: number | null;
  openingRange: { m1: number | null; m5: number | null };
  trailLevel: number | null;
  focused: boolean;
  armed: "trim" | "move" | null;
  command: Command;
  onFocus: () => void;
  onRange: (barSize: string, range: string) => void;
  onModify: (orderId: string, price: number) => void;
  onTrimClick: (price: number) => void;
  onDisarm: () => void;
  barSizes: string[];
  ranges: string[];
};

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
  const overlays = useMemo(() => overlaysFor(props.barSize), [props.barSize]);
  const intraday = !DAILY.includes(props.barSize);

  // Orders arrive as a new array on every book push. Redraw lines only when one moves.
  const orderKey = useMemo(
    () => props.orders.map((order) => `${order.id}:${order.type}:${orderPrice(order)}:${order.active}`).join("|"),
    [props.orders],
  );
  const ordersRef = useRef(props.orders);
  ordersRef.current = props.orders;

  useEffect(() => {
    const el = plotRef.current;
    if (!el) return;
    const chart = createChart(el, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: C.bg },
        textColor: C.text,
        fontFamily: "Inter, system-ui, sans-serif",
        fontSize: 11,
      },
      grid: { vertLines: { color: C.grid }, horzLines: { color: C.grid } },
      rightPriceScale: { borderColor: C.border, scaleMargins: { top: 0.08, bottom: 0.2 } },
      timeScale: {
        borderColor: C.border,
        timeVisible: !DAILY.includes(props.barSize),
        secondsVisible: false,
        rightOffset: 4,
      },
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
        chart.addLineSeries({
          color: overlay.color,
          lineWidth: 1,
          priceLineVisible: false,
          lastValueVisible: false,
          crosshairMarkerVisible: false,
        }),
      ]),
    );
    chart.subscribeCrosshairMove((point) => {
      cross.current = point.point ? candles.coordinateToPrice(point.point.y) : null;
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

  useEffect(() => {
    const chart = chartRef.current;
    const candles = candleRef.current;
    if (!chart || !candles || props.bars.length === 0) return;
    const nextSig = `${props.symbol}|${props.barSize}|${props.range}|${props.bars[0]?.time}`;
    const volumeColor = (bar: Bar) => (bar.close >= bar.open ? "rgba(46,189,133,0.35)" : "rgba(240,97,109,0.35)");
    const grew = props.bars.length - shown.current;
    if (signature.current !== nextSig || grew < 0 || grew > 1) {
      candles.setData(
        props.bars.map((bar) => ({ time: bar.time as UTCTimestamp, open: bar.open, high: bar.high, low: bar.low, close: bar.close })),
      );
      volumeRef.current?.setData(
        props.bars.map((bar) => ({ time: bar.time as UTCTimestamp, value: bar.volume, color: volumeColor(bar) })),
      );
      for (const overlay of computed) {
        overlayRef.current.get(overlay.key)?.setData(
          overlay.points.map((point) => ({ time: point.time as UTCTimestamp, value: point.value })),
        );
      }
      if (signature.current !== nextSig) chart.timeScale().fitContent();
      signature.current = nextSig;
      shown.current = props.bars.length;
      return;
    }
    // Same view: update or append the last bar and keep the trader's zoom.
    const bar = props.bars[props.bars.length - 1];
    const time = bar.time as UTCTimestamp;
    candles.update({ time, open: bar.open, high: bar.high, low: bar.low, close: bar.close });
    volumeRef.current?.update({ time, value: bar.volume, color: volumeColor(bar) });
    for (const overlay of computed) {
      const last = overlay.points[overlay.points.length - 1];
      if (last) overlayRef.current.get(overlay.key)?.update({ time: last.time as UTCTimestamp, value: last.value });
    }
    shown.current = props.bars.length;
  }, [props.bars, props.symbol, props.barSize, props.range, computed]);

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
    if (plot && !drag.current && !props.armed) plot.style.cursor = hitOrder(event) ? "ns-resize" : "";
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
    // Snap back to the working price. The book push after the modify moves it for real,
    // and a refused modify leaves the line where the order actually rests.
    lines.current.get(current.id)?.applyOptions({ price: current.origin });
    if (Math.abs(current.price - current.origin) < 0.005) {
      props.onDisarm();
      return;
    }
    props.onModify(current.id, roundPx(current.price));
  }

  const legend = computed.map((overlay) => ({
    key: overlay.key,
    label: overlay.label,
    color: overlay.color,
    value: overlay.points[overlay.points.length - 1]?.value,
  }));

  return (
    <section className={`pane ${props.focused ? "focused" : ""}`} onPointerDown={props.onFocus}>
      <header className="pane-head">
        <select aria-label="Bar size" value={props.barSize} onChange={(event) => props.onRange(event.target.value, props.range)}>
          {props.barSizes.map((size) => (
            <option key={size}>{size}</option>
          ))}
        </select>
        <select aria-label="Range" value={props.range} onChange={(event) => props.onRange(props.barSize, event.target.value)}>
          {props.ranges.map((range) => (
            <option key={range}>{range}</option>
          ))}
        </select>
        <div className="legend">
          {legend.map((item) => (
            <span key={item.key}>
              <i style={{ background: item.color }} />
              {item.label} <span className="num">{item.value == null ? "—" : px(item.value)}</span>
            </span>
          ))}
        </div>
        {props.error ? <span className="pane-error" title={props.error}>{props.error}</span> : null}
      </header>
      <div
        className={`plot ${props.armed ? "armed" : ""}`}
        ref={plotRef}
        onPointerDownCapture={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
      />
    </section>
  );
}
