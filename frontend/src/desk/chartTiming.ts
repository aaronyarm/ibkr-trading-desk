// Click-to-drawn chart times. A symbol or timeframe change marks each pane it will reload; the pane
// reports back once it has drawn the bars it was waiting for, and the desk keeps the numbers.

type Waiting = { symbol: string; barSize: string; range: string; at: number };
type Report = (message: Record<string, unknown>) => void;

// A wait older than this was never answered (the symbol did not change for a pinned pane, a load
// failed, the tab slept). It is dropped, never reported.
const STALE_MS = 60_000;

const waiting = new Map<string, Waiting>();
let report: Report | null = null;

export function setChartTimingReport(next: Report | null): void {
  report = next;
}

// A hidden tab draws late (frames are paused), so its waits would read as slow loads. Drop them.
if (typeof document !== "undefined") {
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) waiting.clear();
  });
}

// A pane that was not on screen when the change was made (another layout, the phone's trade tab)
// would report the whole time it was hidden, so it forgets an old wait when it mounts. A wait from
// the same click that mounted it (picking a symbol on the phone opens the chart tab) is kept.
const MOUNT_GRACE_MS = 300;

export function forgetChart(paneId: string): void {
  const wait = waiting.get(paneId);
  if (wait && performance.now() - wait.at > MOUNT_GRACE_MS) waiting.delete(paneId);
}

export function expectChart(paneId: string, symbol: string, barSize: string, range: string): void {
  waiting.set(paneId, { symbol: symbol.toUpperCase(), barSize, range, at: performance.now() });
}

// Call after the pane drew a new data set. Measured on the next frame, when the bars are on screen.
export function chartDrawn(paneId: string, symbol: string, barSize: string, range: string): void {
  if (!waiting.has(paneId)) return;
  requestAnimationFrame(() => {
    const wait = waiting.get(paneId);
    if (!wait) return;
    const ms = performance.now() - wait.at;
    if (ms > STALE_MS) {
      waiting.delete(paneId);
      return;
    }
    if (wait.symbol !== symbol.toUpperCase() || wait.barSize !== barSize || wait.range !== range) return;
    waiting.delete(paneId);
    report?.({ type: "chartTiming", paneId, symbol: wait.symbol, barSize, range, ms: Math.round(ms) });
  });
}
