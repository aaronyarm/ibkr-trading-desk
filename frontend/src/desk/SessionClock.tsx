import { useEffect, useState } from "react";

// New York session clock: what phase the market is in and how long until the next one.
// Weekends are skipped; exchange holidays are not known here.
const PHASES: { at: number; label: string }[] = [
  { at: 4 * 60, label: "Premarket" },
  { at: 9 * 60 + 30, label: "Open" },
  { at: 9 * 60 + 35, label: "5m OR set" },
  { at: 16 * 60, label: "Close" },
  { at: 20 * 60, label: "After hours end" },
];

function nyParts(now: Date): { weekday: number; seconds: number; clock: string } {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York",
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  }).formatToParts(now);
  const get = (type: string) => parts.find((part) => part.type === type)?.value ?? "0";
  const weekday = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].indexOf(get("weekday"));
  const hour = Number(get("hour"));
  const minute = Number(get("minute"));
  const second = Number(get("second"));
  return { weekday, seconds: hour * 3600 + minute * 60 + second, clock: `${get("hour")}:${get("minute")}:${get("second")}` };
}

function span(seconds: number): string {
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  const two = (value: number) => String(value).padStart(2, "0");
  return h ? `${h}:${two(m)}:${two(s)}` : `${m}:${two(s)}`;
}

export function sessionStatus(now: Date): { phase: string; next: string; tone: "open" | "ext" | "closed" } {
  const { weekday, seconds } = nyParts(now);
  const weekend = weekday === 0 || weekday === 6;
  const minutes = seconds / 60;
  const phase =
    weekend || minutes < 4 * 60 || minutes >= 20 * 60
      ? "Closed"
      : minutes < 9 * 60 + 30
        ? "Premarket"
        : minutes < 16 * 60
          ? "Market open"
          : "After hours";
  const tone = phase === "Market open" ? "open" : phase === "Closed" ? "closed" : "ext";
  if (!weekend) {
    const upcoming = PHASES.find((item) => item.at * 60 > seconds);
    if (upcoming) return { phase, next: `${upcoming.label} in ${span(upcoming.at * 60 - seconds)}`, tone };
  }
  // Next weekday's premarket.
  let days = 1;
  while ([0, 6].includes((weekday + days) % 7)) days += 1;
  const until = days * 86400 - seconds + 4 * 3600;
  return { phase, next: `Premarket in ${span(until)}`, tone };
}

export function SessionClock() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const status = sessionStatus(now);
  return (
    <div className={`session-clock ${status.tone}`} title="New York time. Exchange holidays are not taken into account.">
      <span className="num">{nyParts(now).clock} ET</span>
      <b>{status.phase}</b>
      <span className="faint">{status.next}</span>
    </div>
  );
}
