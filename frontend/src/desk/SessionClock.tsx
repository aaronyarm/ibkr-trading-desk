import { memo, useEffect, useState } from "react";
import type { CalendarDay } from "./types";

// New York session clock: the market's phase and how long until the next one.
// Holidays and 1 pm early closes come from the desk's NYSE calendar.

// Building a DateTimeFormat costs far more than using one; the clock asks every second.
const NY_PARTS = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  weekday: "short",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

function nyParts(now: Date): { date: string; weekday: number; seconds: number; clock: string } {
  const parts = NY_PARTS.formatToParts(now);
  const get = (type: string) => parts.find((part) => part.type === type)?.value ?? "0";
  const weekday = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].indexOf(get("weekday"));
  const seconds = Number(get("hour")) * 3600 + Number(get("minute")) * 60 + Number(get("second"));
  return { date: `${get("year")}-${get("month")}-${get("day")}`, weekday, seconds, clock: `${get("hour")}:${get("minute")}:${get("second")}` };
}

function span(seconds: number): string {
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  const two = (value: number) => String(value).padStart(2, "0");
  if (d) return `${d}d ${h}h`;
  return h ? `${h}:${two(m)}:${two(s)}` : `${m}:${two(s)}`;
}

function addDays(iso: string, days: number): { iso: string; weekday: number } {
  const day = new Date(`${iso}T12:00:00Z`);
  day.setUTCDate(day.getUTCDate() + days);
  return { iso: day.toISOString().slice(0, 10), weekday: day.getUTCDay() };
}

export function sessionStatus(now: Date, calendar: CalendarDay[]): { phase: string; next: string; tone: "open" | "ext" | "closed" } {
  const { date, weekday, seconds } = nyParts(now);
  const byDate = new Map(calendar.map((item) => [item.date, item]));
  const closedDay = (iso: string, day: number) => day === 0 || day === 6 || (byDate.get(iso) && !byDate.get(iso)!.close);
  const today = byDate.get(date);
  if (!closedDay(date, weekday)) {
    const close = today?.close ? 13 * 3600 : 16 * 3600;
    const extEnd = today?.close ? 17 * 3600 : 20 * 3600;
    const steps: [number, string][] = [
      [4 * 3600, "Premarket"],
      [9.5 * 3600, "Open"],
      [9.5 * 3600 + 300, "5m OR set"],
      [close, today?.close ? "Early close (1 pm)" : "Close"],
      [extEnd, "After hours end"],
    ];
    const phase = seconds < 4 * 3600 || seconds >= extEnd ? "Closed" : seconds < 9.5 * 3600 ? "Premarket" : seconds < close ? "Market open" : "After hours";
    const tone = phase === "Market open" ? "open" : phase === "Closed" ? "closed" : "ext";
    const upcoming = steps.find(([at]) => at > seconds);
    if (upcoming) return { phase: today?.close && phase === "Market open" ? "Open · closes 1 pm" : phase, next: `${upcoming[1]} in ${span(upcoming[0] - seconds)}`, tone };
  }
  // Next trading day's premarket, skipping weekends and holidays.
  let ahead = 1;
  let next = addDays(date, ahead);
  while (closedDay(next.iso, next.weekday) && ahead < 14) {
    ahead += 1;
    next = addDays(date, ahead);
  }
  const holiday = today && !today.close && weekday !== 0 && weekday !== 6 ? today.name : "";
  return { phase: holiday ? `Closed · ${holiday}` : "Closed", next: `Premarket in ${span(ahead * 86400 - seconds + 4 * 3600)}`, tone: "closed" };
}

// Memoised: it keeps its own one-second clock, so desk updates need not re-render it.
export const SessionClock = memo(function SessionClock(props: { calendar: CalendarDay[] }) {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const status = sessionStatus(now, props.calendar);
  const ny = nyParts(now);
  const soon = props.calendar.find((item) => item.date >= ny.date);
  return (
    <div
      className={`session-clock ${status.tone}`}
      title={`New York time.${soon ? ` Next: ${soon.name} ${soon.date}${soon.close ? " (closes 1 pm)" : " (closed)"}.` : ""}`}
    >
      <span className="num">{ny.clock} ET</span>
      <b>{status.phase}</b>
      <span className="faint">{status.next}</span>
    </div>
  );
});
