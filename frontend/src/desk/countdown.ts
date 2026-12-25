// Time left until the forming bar closes, shown under the live price on the price axis
// the way TradingView does. Times are Unix seconds; sessions are New York regular hours
// (9:30-16:00), or 4:00-20:00 when the chart includes extended hours.
// Holidays and early closes are not known here, so on those days the count runs to the normal close.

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
const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const OPEN = 9.5 * 3600;
const CLOSE = 16 * 3600;
const EXT_OPEN = 4 * 3600;
const EXT_CLOSE = 20 * 3600;

type NyTime = { year: number; month: number; day: number; weekday: number; seconds: number };

function ny(stamp: number): NyTime {
  const parts = NY_PARTS.formatToParts(new Date(stamp * 1000));
  const get = (type: string) => parts.find((part) => part.type === type)?.value ?? "0";
  return {
    year: Number(get("year")),
    month: Number(get("month")),
    day: Number(get("day")),
    weekday: WEEKDAYS.indexOf(get("weekday")),
    seconds: Number(get("hour")) * 3600 + Number(get("minute")) * 60 + Number(get("second")),
  };
}

/** Bar length in seconds for an intraday bar size such as "5 min" or "1 hour"; null for daily and longer. */
export function barSeconds(barSize: string): number | null {
  const match = /^(\d+)\s*(sec|secs|min|mins|hour|hours)$/.exec(barSize.trim());
  if (!match) return null;
  const count = Number(match[1]);
  const unit = match[2].startsWith("sec") ? 1 : match[2].startsWith("min") ? 60 : 3600;
  return count * unit;
}

/**
 * When the bar that started at barStart closes, or null when it is not forming now
 * (market closed, or the newest bar is from an earlier period).
 */
export function barCloseAt(barSize: string, barStart: number, now: number, ext: boolean): number | null {
  const clock = ny(now);
  const midnight = now - clock.seconds;
  const weekday = clock.weekday >= 1 && clock.weekday <= 5;
  const seconds = barSeconds(barSize);
  if (seconds != null) {
    if (!weekday) return null;
    const open = midnight + (ext ? EXT_OPEN : OPEN);
    const close = midnight + (ext ? EXT_CLOSE : CLOSE);
    if (now < open || now >= close) return null;
    // A bar that would run past the close (a 1 hour bar from 15:30) ends at the close.
    const end = Math.min(barStart + seconds, close);
    return barStart <= now && now < end ? end : null;
  }
  // Daily, weekly and monthly bars hold regular hours only.
  if (!weekday || clock.seconds < OPEN || clock.seconds >= CLOSE) return null;
  const todayClose = midnight + CLOSE;
  if (barSize === "1 day") return todayClose;
  if (barSize === "1 week") return todayClose + (5 - clock.weekday) * 86400;
  if (barSize === "1 month") {
    // Last weekday of the month.
    const last = new Date(Date.UTC(clock.year, clock.month, 0));
    while (last.getUTCDay() === 0 || last.getUTCDay() === 6) last.setUTCDate(last.getUTCDate() - 1);
    return todayClose + (last.getUTCDate() - clock.day) * 86400;
  }
  return null;
}

/** "mm:ss" under an hour, "hh:mm:ss" under a day, "Nd hh:mm" beyond. */
export function formatCountdown(left: number): string {
  const total = Math.max(0, Math.floor(left));
  const d = Math.floor(total / 86400);
  const h = Math.floor((total % 86400) / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const two = (value: number) => String(value).padStart(2, "0");
  if (d) return `${d}d ${two(h)}:${two(m)}`;
  if (h) return `${two(h)}:${two(m)}:${two(s)}`;
  return `${two(m)}:${two(s)}`;
}
