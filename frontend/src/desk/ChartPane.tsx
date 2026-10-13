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
import { ema, vwap } from "./indicators";
import type { Bar, WorkingOrder } from "./types";
import { roundPx } from "./format";

type Command = { id: number; type: "fit" | "in" | "out" | "hline" } | null;

type Props = {
  paneId: string;
  symbol: string;
  barSize: string;
  range: string;
  bars: Bar[];
  error: string;
  orders: WorkingOrder[];
  avgCost: number | null;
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

export function ChartPane(props: Props) {
  const plotRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const lines = useRef<Map<string, IPriceLine>>(new Map());
  const cross = useRef<number | null>(null);
  const drag = useRef<{ id: string; origin: number; price: number } | null>(null);
  const signature = useRef("");
  const shown = useRef(0);
  // Orders arrive as a new array on every book push. Redraw lines only when one moves.
  const orderKey = useMemo(
    () =>
      props.orders
        .map((order) => `${order.id}:${order.type}:${order.type === "STP" ? order.stopPrice : order.limitPrice}`)
        .join("|"),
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
        background: { type: ColorType.Solid, color: "#171c24" },
        textColor: "#93a0b0",
        fontFamily: "IBM Plex Sans, sans-serif",
        fontSize: 11,
      },
      grid: {
        vertLines: { color: "rgba(42,49,64,0.55)" },
        horzLines: { color: "rgba(42,49,64,0.55)" },
      },
      rightPriceScale: { borderColor: "#2a3340" },
      timeScale: {
        borderColor: "#2a3340",
        timeVisible: props.barSize.includes("min") || props.barSize.includes("hour"),
        secondsVisible: false,
      },
      crosshair: { mode: CrosshairMode.Normal },
      handleScroll: true,
      handleScale: true,
    });
    const candles = chart.addCandlestickSeries({
      upColor: "#1f9d6a",
      downColor: "#e15b64",
      borderUpColor: "#1f9d6a",
      borderDownColor: "#e15b64",
      wickUpColor: "#1f9d6a",
      wickDownColor: "#e15b64",
    });
    const volume = chart.addHistogramSeries({
      priceFormat: { type: "volume" },
      priceScaleId: "vol",
    });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    const emaLine = chart.addLineSeries({
      color: "#7eb6ff",
      lineWidth: 1,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });
    const showVwap = !["1 day", "1 week", "1 month"].includes(props.barSize);
    const vwapLine = showVwap
      ? chart.addLineSeries({
          color: "#d4a656",
          lineWidth: 1,
          priceLineVisible: false,
          lastValueVisible: false,
          crosshairMarkerVisible: false,
        })
      : null;
    chart.subscribeCrosshairMove((point) => {
      if (point.seriesData && candles) {
        const price = candles.coordinateToPrice(point.point?.y ?? -1);
        cross.current = price ?? null;
      }
    });
    chartRef.current = chart;
    candleRef.current = candles;
    (chartRef.current as unknown as { volume?: ISeriesApi<"Histogram"> }).volume = volume;
    (chartRef.current as unknown as { ema?: ISeriesApi<"Line"> }).ema = emaLine;
    (chartRef.current as unknown as { vwap?: ISeriesApi<"Line"> | null }).vwap = vwapLine;
    signature.current = "";
    return () => {
      chart.remove();
      chartRef.current = null;
      candleRef.current = null;
      lines.current.clear();
    };
  }, [props.barSize]);

  useEffect(() => {
    const chart = chartRef.current;
    const candles = candleRef.current;
    if (!chart || !candles || props.bars.length === 0) return;
    const extra = chart as unknown as {
      volume?: ISeriesApi<"Histogram">;
      ema?: ISeriesApi<"Line">;
      vwap?: ISeriesApi<"Line"> | null;
    };
    const nextSig = `${props.symbol}|${props.barSize}|${props.range}|${props.bars[0]?.time}`;
    const volumeColor = (bar: Bar) => (bar.close >= bar.open ? "rgba(31,157,106,0.45)" : "rgba(225,93,100,0.45)");
    const emaPoints = ema(props.bars);
    const vwapPoints = vwap(props.bars, props.barSize !== "1 day");
    const grew = props.bars.length - shown.current;
    if (signature.current !== nextSig || grew < 0 || grew > 1) {
      // New symbol or range, or a history refresh: redraw everything. Fit only on a new view.
      candles.setData(
        props.bars.map((bar) => ({
          time: bar.time as UTCTimestamp,
          open: bar.open,
          high: bar.high,
          low: bar.low,
          close: bar.close,
        })),
      );
      extra.volume?.setData(
        props.bars.map((bar) => ({ time: bar.time as UTCTimestamp, value: bar.volume, color: volumeColor(bar) })),
      );
      extra.ema?.setData(emaPoints.map((point) => ({ time: point.time as UTCTimestamp, value: point.value })));
      extra.vwap?.setData(vwapPoints.map((point) => ({ time: point.time as UTCTimestamp, value: point.value })));
      if (signature.current !== nextSig) chart.timeScale().fitContent();
      signature.current = nextSig;
      shown.current = props.bars.length;
      return;
    }
    // Same view: update or append the last bar and keep the trader's zoom.
    const bar = props.bars[props.bars.length - 1];
    const time = bar.time as UTCTimestamp;
    candles.update({ time, open: bar.open, high: bar.high, low: bar.low, close: bar.close });
    extra.volume?.update({ time, value: bar.volume, color: volumeColor(bar) });
    extra.ema?.update({ time, value: emaPoints[emaPoints.length - 1].value });
    extra.vwap?.update({ time, value: vwapPoints[vwapPoints.length - 1].value });
    shown.current = props.bars.length;
  }, [props.bars, props.symbol, props.barSize, props.range]);

  useEffect(() => {
    const candles = candleRef.current;
    if (!candles || drag.current) return;
    for (const line of lines.current.values()) candles.removePriceLine(line);
    lines.current.clear();
    if (props.avgCost) {
      lines.current.set(
        "avg",
        candles.createPriceLine({
          price: props.avgCost,
          color: "#93a0b0",
          lineStyle: LineStyle.Dashed,
          lineWidth: 1,
          title: "Avg",
        }),
      );
    }
    for (const order of ordersRef.current) {
      const price = order.type === "STP" ? order.stopPrice : order.limitPrice;
      if (price == null) continue;
      lines.current.set(
        order.id,
        candles.createPriceLine({
          price,
          color: order.type === "STP" ? "#d4a656" : "#7eb6ff",
          lineWidth: 2,
          title: order.type === "STP" ? "Stop" : "Limit",
        }),
      );
    }
  }, [orderKey, props.avgCost, props.barSize]);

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
      candleRef.current.createPriceLine({
        price: cross.current,
        color: "#8b97a8",
        lineStyle: LineStyle.Dotted,
        lineWidth: 1,
        title: "",
      });
    }
  }, [props.command]);

  function priceAt(event: React.PointerEvent): number | null {
    const plot = plotRef.current;
    const candles = candleRef.current;
    if (!plot || !candles) return null;
    const rect = plot.getBoundingClientRect();
    return candles.coordinateToPrice(event.clientY - rect.top);
  }

  function hitOrder(event: React.PointerEvent): { id: string; price: number } | null {
    const plot = plotRef.current;
    const candles = candleRef.current;
    if (!plot || !candles) return null;
    const y = event.clientY - plot.getBoundingClientRect().top;
    let best: { id: string; price: number; distance: number } | null = null;
    for (const order of props.orders) {
      const price = order.type === "STP" ? order.stopPrice : order.limitPrice;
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
    const hit = hitOrder(event);
    if (props.armed === "trim") {
      const price = priceAt(event);
      if (price && price > 0) props.onTrimClick(roundPx(price));
      return;
    }
    if (props.armed === "move") {
      const stop = props.orders.find((order) => order.type === "STP");
      const price = priceAt(event);
      if (stop && price) {
        drag.current = { id: stop.id, origin: stop.stopPrice ?? price, price };
        event.currentTarget.setPointerCapture(event.pointerId);
        event.preventDefault();
        event.stopPropagation();
      }
      return;
    }
    if (!hit) return;
    drag.current = { id: hit.id, origin: hit.price, price: hit.price };
    event.currentTarget.setPointerCapture(event.pointerId);
    event.preventDefault();
    event.stopPropagation();
  }

  function onPointerMove(event: React.PointerEvent) {
    if (!drag.current) return;
    const price = priceAt(event);
    if (price == null) return;
    drag.current.price = price;
    lines.current.get(drag.current.id)?.applyOptions({ price });
  }

  function onPointerUp() {
    const current = drag.current;
    drag.current = null;
    if (!current) return;
    if (Math.abs(current.price - current.origin) < 0.005) {
      lines.current.get(current.id)?.applyOptions({ price: current.origin });
      props.onDisarm();
      return;
    }
    // Snap back to the working price. The book push after the modify moves it for real,
    // and a refused modify leaves the line where the order actually rests.
    lines.current.get(current.id)?.applyOptions({ price: current.origin });
    props.onModify(current.id, roundPx(current.price));
  }

  return (
    <section className={`pane ${props.focused ? "focused" : ""}`} onPointerDown={props.onFocus}>
      <header className="pane-head">
        <select
          aria-label="Bar size"
          value={props.barSize}
          onChange={(event) => props.onRange(event.target.value, props.range)}
        >
          {props.barSizes.map((size) => (
            <option key={size}>{size}</option>
          ))}
        </select>
        <select
          aria-label="Range"
          value={props.range}
          onChange={(event) => props.onRange(props.barSize, event.target.value)}
        >
          {props.ranges.map((range) => (
            <option key={range}>{range}</option>
          ))}
        </select>
        {props.error ? <span className="pane-error">{props.error}</span> : null}
      </header>
      <div
        className="plot"
        ref={plotRef}
        onPointerDownCapture={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
      />
    </section>
  );
}
