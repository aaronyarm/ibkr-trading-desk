// Page performance check, on only when the URL has ?perf=1. It measures how busy the page keeps the
// main thread and how smooth its frames are, for 30 s after a short settle, then shows the result
// and sends it to the desk (/api/page-perf). It works the same on a phone, where there is no console.
//
// Busy share: a MessageChannel ping loop runs whenever the thread is free; a gap over 1 ms between
// pings is time something else (scripts, layout, paint) held it. Frames: requestAnimationFrame deltas.
// Both work in Safari, unlike the long-task and long-animation-frame observers.

import { loadLayout } from "./layout";

type Send = (message: Record<string, unknown>) => boolean;

const SETTLE_MS = 5_000;
const RUN_MS = 30_000;
// One run per page load (React's dev mode runs effects twice).
let ran = false;

export function perfRequested(): boolean {
  return new URLSearchParams(location.search).get("perf") === "1";
}

function quantile(sorted: number[], pct: number): number | null {
  if (!sorted.length) return null;
  return +sorted[Math.max(0, Math.ceil((pct / 100) * sorted.length) - 1)].toFixed(1);
}

function chartsOnScreen(): number {
  return [...document.querySelectorAll<HTMLElement>(".tv-lightweight-charts")].filter((el) => el.offsetParent !== null).length;
}

function banner(text: string): HTMLDivElement {
  const box = document.createElement("div");
  box.style.cssText =
    "position:fixed;left:8px;bottom:8px;z-index:99999;max-width:min(92vw,420px);padding:8px 10px;border-radius:6px;" +
    "background:rgba(10,14,20,0.92);color:#e6edf3;font:12px/1.4 ui-monospace,monospace;white-space:pre-wrap;" +
    "border:1px solid #3d4b5c;pointer-events:auto";
  box.textContent = text;
  box.title = "Tap to close";
  box.addEventListener("click", () => box.remove());
  document.body.appendChild(box);
  return box;
}

export async function runPerfCheck(send: Send): Promise<void> {
  if (ran) return;
  ran = true;
  const box = banner(`Perf check: settling ${SETTLE_MS / 1000} s, then measuring ${RUN_MS / 1000} s. Leave the page alone.`);
  await new Promise((resolve) => setTimeout(resolve, SETTLE_MS));
  box.textContent = `Perf check: measuring ${RUN_MS / 1000} s…`;

  let hidden = false;
  const onHide = () => {
    if (document.hidden) hidden = true;
  };
  document.addEventListener("visibilitychange", onHide);

  const gaps: number[] = [];
  let busy = 0;
  let running = true;
  const channel = new MessageChannel();
  let lastPing = performance.now();
  channel.port1.onmessage = () => {
    const now = performance.now();
    const gap = now - lastPing;
    if (gap > 1) {
      busy += gap;
      gaps.push(gap);
    }
    lastPing = now;
    if (running) channel.port2.postMessage(0);
  };
  channel.port2.postMessage(0);

  const frames: number[] = [];
  let lastFrame = performance.now();
  const frame = (time: number) => {
    frames.push(time - lastFrame);
    lastFrame = time;
    if (running) requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);

  const started = performance.now();
  await new Promise((resolve) => setTimeout(resolve, RUN_MS));
  running = false;
  channel.port1.close();
  document.removeEventListener("visibilitychange", onHide);
  const wall = performance.now() - started;

  if (hidden) {
    box.textContent = "Perf check: the page was hidden during the run, so the numbers would be wrong. Reload to try again.";
    return;
  }
  // A covered window or a backgrounded app can pause frames without the page counting as hidden.
  // Under 10 frames a second the run did not see a drawing page; its numbers would mislead.
  if (frames.length < (wall / 1000) * 10) {
    box.textContent = `Perf check: only ${frames.length} frames in ${Math.round(wall / 1000)} s, so the page was not on screen. Keep it in front and reload to try again.`;
    return;
  }
  gaps.sort((a, b) => a - b);
  // The first delta is from the start time, not a real frame.
  const frameTimes = frames.slice(1).sort((a, b) => a - b);
  const layout = loadLayout();
  const result = {
    seconds: +(wall / 1000).toFixed(1),
    busyPct: +((busy / wall) * 100).toFixed(1),
    gapP95: quantile(gaps, 95),
    gapMax: quantile(gaps, 100),
    fps: +(frameTimes.length / (wall / 1000)).toFixed(1),
    frameP50: quantile(frameTimes, 50),
    frameP95: quantile(frameTimes, 95),
    frameP99: quantile(frameTimes, 99),
    frameMax: quantile(frameTimes, 100),
    framesOver50: frameTimes.filter((value) => value > 50).length,
    charts: chartsOnScreen(),
    layoutCharts: layout.charts,
    overlays: layout.overlays.length,
    width: window.innerWidth,
    height: window.innerHeight,
    dpr: window.devicePixelRatio,
    userAgent: navigator.userAgent,
  };
  const sent = send({ type: "pagePerf", ...result });
  box.textContent =
    `Perf check (${result.seconds} s, ${result.charts} chart${result.charts === 1 ? "" : "s"} on screen)\n` +
    `busy ${result.busyPct}% · gap p95 ${result.gapP95} ms\n` +
    `${result.fps} fps · frame p95 ${result.frameP95} ms · max ${result.frameMax} ms · ${result.framesOver50} over 50 ms\n` +
    (sent ? "Sent to the desk. Tap to close." : "Not sent: the desk socket was down. Tap to close.");
}
