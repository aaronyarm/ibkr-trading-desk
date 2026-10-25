import { useEffect, useState } from "react";
import { sessionStatus } from "./SessionClock";
import type { CalendarDay, Health } from "./types";

/**
 * The phone hides the desktop status bar, so this one line answers the same questions:
 * which account, can I trade, are quotes live and fresh, and is the market open.
 * A tap shows the full status text the desktop shows on hover.
 */
export function PhoneStatus(props: {
  connected: boolean;
  mode: string;
  ready: boolean;
  delayed: boolean;
  loginPending: boolean;
  feed: Health | undefined;
  health: "ok" | "warn" | "bad";
  detail: string;
  calendar: CalendarDay[];
}) {
  const [now, setNow] = useState(() => new Date());
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), 5000);
    return () => window.clearInterval(timer);
  }, []);
  const session = sessionStatus(now, props.calendar);
  const broker = props.mode === "live" || props.mode === "paper";
  const parts: { text: string; tone?: "up" | "down" | "flat" }[] = [];
  if (!props.connected) {
    parts.push({ text: "Desk service offline", tone: "down" });
  } else {
    parts.push({ text: props.mode === "live" ? "Live" : props.mode === "paper" ? "Paper" : props.mode === "down" ? "Offline" : "Demo" });
    if (props.loginPending) parts.push({ text: "Approve IB login in IBKR Mobile", tone: "flat" });
    else if (broker) parts.push(props.ready ? { text: "Orders on", tone: "up" } : { text: "Orders off", tone: "down" });
    if (broker && props.ready) {
      if (props.feed && !props.feed.ok) parts.push({ text: `${props.feed.reason} · entries blocked`, tone: "down" });
      else if (props.delayed) parts.push({ text: "Delayed quotes", tone: "flat" });
      else if (props.feed?.quoteAge != null) parts.push({ text: `Quotes ${props.feed.quoteAge.toFixed(1)} s` });
    }
  }
  parts.push({ text: session.phase, tone: session.tone === "open" ? "up" : undefined });
  return (
    <button type="button" className="phone-status" aria-expanded={open} onClick={() => setOpen((value) => !value)}>
      <span className={`dot ${props.health}`} />
      <span className="phone-status-line">
        {parts.map((part, index) => (
          <span key={index} className={part.tone ?? ""}>
            {part.text}
          </span>
        ))}
      </span>
      {open && props.detail ? <span className="phone-status-detail">{props.detail}</span> : null}
    </button>
  );
}
