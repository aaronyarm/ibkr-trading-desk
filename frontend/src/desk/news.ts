import type { Bar, NewsBrief, Sentiment } from "./types";

export type Bucket = {
  time: number;
  items: NewsBrief[];
  positive: number;
  negative: number;
  neutral: number;
  unscored: number;
};

const DAILY = new Set(["1 day"]);
const LONG = new Set(["1 week", "1 month"]);
const STEP: Record<string, number> = {
  "1 min": 60,
  "3 min": 180,
  "5 min": 300,
  "15 min": 900,
  "30 min": 1800,
  "1 hour": 3600,
  "4 hour": 14400,
  "12 hour": 43200,
};

const NY_DATE = new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit" });

function nyDayStart(stamp: number): number {
  // Midnight UTC of the New York calendar date, the stamp IB uses for daily bars.
  const [year, month, day] = NY_DATE.format(new Date(stamp * 1000)).split("-").map(Number);
  return Date.UTC(year, month - 1, day) / 1000;
}

function lowerBound(times: number[], value: number): number {
  let low = 0;
  let high = times.length;
  while (low < high) {
    const mid = (low + high) >> 1;
    if (times[mid] < value) low = mid + 1;
    else high = mid;
  }
  return low;
}

function utcDay(stamp: number): number {
  return Math.floor(stamp / 86400) * 86400;
}

/**
 * The bar each article belongs to. An article lands on the bar it was published in.
 * Published while no bar was open (a weekend, overnight) it lands on the next bar,
 * and the tooltip still shows its real time.
 */
export function bucketNews(bars: Bar[], news: NewsBrief[], barSize: string): Map<number, Bucket> {
  const buckets = new Map<number, Bucket>();
  if (bars.length === 0 || news.length === 0) return buckets;
  const times = bars.map((bar) => bar.time);
  const days = DAILY.has(barSize) || LONG.has(barSize) ? bars.map((bar) => utcDay(bar.time)) : null;
  const step = STEP[barSize] ?? 86400;

  for (const item of news) {
    let index: number;
    if (days && DAILY.has(barSize)) {
      index = lowerBound(days, nyDayStart(item.time));
      if (index >= bars.length) continue;
    } else if (days) {
      index = lowerBound(days, nyDayStart(item.time) + 1) - 1;
      if (index < 0) continue;
    } else {
      index = lowerBound(times, item.time + 1) - 1;
      if (index < 0) continue;
      if (item.time >= times[index] + step) {
        index += 1;
        if (index >= bars.length) continue;
      }
    }
    const time = bars[index].time;
    let bucket = buckets.get(time);
    if (!bucket) {
      bucket = { time, items: [], positive: 0, negative: 0, neutral: 0, unscored: 0 };
      buckets.set(time, bucket);
    }
    bucket.items.push(item);
    if (item.sentiment === "positive") bucket.positive += 1;
    else if (item.sentiment === "negative") bucket.negative += 1;
    else if (item.sentiment === "neutral") bucket.neutral += 1;
    else bucket.unscored += 1;
  }
  for (const bucket of buckets.values()) bucket.items.sort((a, b) => b.time - a.time);
  return buckets;
}

export const SENTIMENT_COLOR: Record<string, string> = {
  positive: "#2ebd85",
  negative: "#f0616d",
  neutral: "#8592a6",
  mixed: "#e8b04a",
  none: "#6e9bff",
};

/** Marker colour shows Massive's scores as they are: one tone, or amber when they disagree. */
export function bucketTone(bucket: Bucket): keyof typeof SENTIMENT_COLOR {
  const scored = [bucket.positive && "positive", bucket.negative && "negative"].filter(Boolean);
  if (scored.length > 1) return "mixed";
  if (bucket.positive) return "positive";
  if (bucket.negative) return "negative";
  if (bucket.neutral) return "neutral";
  return "none";
}

export function sentimentLabel(value: Sentiment): string {
  return value ?? "not scored";
}

const TIME = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

export function newsTime(stamp: number): string {
  return `${TIME.format(new Date(stamp * 1000))} ET`;
}

export function ago(stamp: number, now = Date.now() / 1000): string {
  const seconds = Math.max(0, now - stamp);
  if (seconds < 3600) return `${Math.max(1, Math.round(seconds / 60))}m`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)}h`;
  if (seconds < 86400 * 30) return `${Math.round(seconds / 86400)}d`;
  return newsTime(stamp).replace(/,.*$/, "");
}

const NY_DAY_KEY = new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit" });

// Formatting a date is slow and a chart asks for every bar's date on every update. A bar's time never
// changes its date, so each is formatted once. Cleared when it grows past any chart's worth of bars.
const NY_DAYS = new Map<number, string>();
const UTC_DAYS = new Map<number, string>();
function dayOf(cache: Map<number, string>, time: number, format: (time: number) => string): string {
  let day = cache.get(time);
  if (day === undefined) {
    if (cache.size > 50_000) cache.clear();
    day = format(time);
    cache.set(time, day);
  }
  return day;
}

/** The New York date of each bar, as YYYY-MM-DD, for matching across bar sizes. */
export function barDays(bars: Bar[], barSize: string): string[] {
  if (DAILY.has(barSize) || LONG.has(barSize)) return bars.map((bar) => dayOf(UTC_DAYS, bar.time, (time) => new Date(time * 1000).toISOString().slice(0, 10)));
  return bars.map((bar) => dayOf(NY_DAYS, bar.time, (time) => NY_DAY_KEY.format(new Date(time * 1000))));
}

/**
 * The bar in this pane that matches a moment from another pane. A daily moment lands on the
 * first intraday bar of that day; an intraday moment lands on its daily bar.
 */
export function matchBar(bars: Bar[], days: string[], barSize: string, time: number, fromDaily: boolean): number | null {
  if (bars.length === 0) return null;
  const day = fromDaily ? new Date(time * 1000).toISOString().slice(0, 10) : NY_DAY_KEY.format(new Date(time * 1000));
  if (DAILY.has(barSize) || LONG.has(barSize)) {
    let low = 0;
    let high = days.length;
    while (low < high) {
      const mid = (low + high) >> 1;
      if (days[mid] <= day) low = mid + 1;
      else high = mid;
    }
    const index = low - 1;
    return index >= 0 ? bars[index].time : null;
  }
  if (fromDaily) {
    const index = days.findIndex((value) => value >= day);
    return index >= 0 && days[index] === day ? bars[index].time : null;
  }
  const times = bars.map((bar) => bar.time);
  const index = lowerBound(times, time + 1) - 1;
  return index >= 0 ? bars[index].time : null;
}
