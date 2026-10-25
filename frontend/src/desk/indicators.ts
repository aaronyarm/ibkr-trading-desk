import type { Bar } from "./types";

export function ema(bars: Bar[], period = 9): { time: number; value: number }[] {
  if (bars.length === 0) return [];
  const k = 2 / (period + 1);
  let prev = bars[0].close;
  return bars.map((bar, index) => {
    prev = index === 0 ? bar.close : bar.close * k + prev * (1 - k);
    return { time: bar.time, value: prev };
  });
}

export function vwap(bars: Bar[], resetDaily: boolean): { time: number; value: number }[] {
  let pv = 0;
  let volume = 0;
  let day = -1;
  return bars.map((bar) => {
    // The UTC day number: the same day test as the date string, without building one per bar per tick.
    const stamp = Math.floor(bar.time / 86400);
    if (resetDaily && stamp !== day) {
      pv = 0;
      volume = 0;
      day = stamp;
    }
    const typical = (bar.high + bar.low + bar.close) / 3;
    pv += typical * bar.volume;
    volume += bar.volume;
    return { time: bar.time, value: volume ? pv / volume : typical };
  });
}

export function sma(bars: Bar[], period: number): { time: number; value: number }[] {
  const out: { time: number; value: number }[] = [];
  let sum = 0;
  bars.forEach((bar, index) => {
    sum += bar.close;
    if (index >= period) sum -= bars[index - period].close;
    if (index >= period - 1) out.push({ time: bar.time, value: sum / period });
  });
  return out;
}

/** Simple average of volume over the last `period` bars (50 on a daily chart = the 50-day average volume). */
export function volumeSma(bars: Bar[], period = 50): { time: number; value: number }[] {
  const out: { time: number; value: number }[] = [];
  let sum = 0;
  bars.forEach((bar, index) => {
    sum += bar.volume;
    if (index >= period) sum -= bars[index - period].volume;
    if (index >= period - 1) out.push({ time: bar.time, value: sum / period });
  });
  return out;
}

/** VWAP from the first bar at or after `anchor`. A daily anchor (midnight UTC) starts an intraday chart at that day's first bar. */
export function anchoredVwap(bars: Bar[], anchor: number): { time: number; value: number }[] {
  const out: { time: number; value: number }[] = [];
  let pv = 0;
  let volume = 0;
  for (const bar of bars) {
    if (bar.time < anchor) continue;
    const typical = (bar.high + bar.low + bar.close) / 3;
    pv += typical * bar.volume;
    volume += bar.volume;
    out.push({ time: bar.time, value: volume ? pv / volume : typical });
  }
  return out;
}

/** Donchian channel: highest high and lowest low of the previous `period` bars (today's bar excluded, so a break shows). */
export function donchian(bars: Bar[], period = 20): { upper: { time: number; value: number }[]; lower: { time: number; value: number }[] } {
  const upper: { time: number; value: number }[] = [];
  const lower: { time: number; value: number }[] = [];
  for (let index = period; index < bars.length; index += 1) {
    let high = -Infinity;
    let low = Infinity;
    for (let back = index - period; back < index; back += 1) {
      high = Math.max(high, bars[back].high);
      low = Math.min(low, bars[back].low);
    }
    upper.push({ time: bars[index].time, value: high });
    lower.push({ time: bars[index].time, value: low });
  }
  return { upper, lower };
}

/** Keltner channel: 20 EMA of close plus and minus 2 x ATR(10). */
export function keltner(bars: Bar[], period = 20, atrPeriod = 10, mult = 2): { upper: { time: number; value: number }[]; lower: { time: number; value: number }[] } {
  const mid = ema(bars, period);
  const upper: { time: number; value: number }[] = [];
  const lower: { time: number; value: number }[] = [];
  let atr = 0;
  bars.forEach((bar, index) => {
    const prev = index ? bars[index - 1].close : bar.close;
    const range = Math.max(bar.high - bar.low, Math.abs(bar.high - prev), Math.abs(bar.low - prev));
    atr = index < atrPeriod ? (atr * index + range) / (index + 1) : (atr * (atrPeriod - 1) + range) / atrPeriod;
    if (index >= period - 1) {
      upper.push({ time: bar.time, value: mid[index].value + mult * atr });
      lower.push({ time: bar.time, value: mid[index].value - mult * atr });
    }
  });
  return { upper, lower };
}
