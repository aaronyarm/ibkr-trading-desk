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
  let day = "";
  return bars.map((bar) => {
    const stamp = new Date(bar.time * 1000).toISOString().slice(0, 10);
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
