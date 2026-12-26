# Architecture

## Overview

```
 Browser (PC, iPhone)                    Server (hetzner-sa)
 ┌───────────────────────┐   Tailscale   ┌──────────────────────────────────────────────┐
 │ React + Vite page     │◀────────────▶│ tailscale serve :8443 ─▶ desk :8787 (FastAPI) │
 │ lightweight-charts    │  https / wss │                            │                  │
 └───────────────────────┘               │          ib_async ─────────┤ 127.0.0.1 only   │
                                         │                            ▼                  │
                                         │   IB Gateway (IBC, Xvfb)  paper :4002 / live :4001
                                         │                            │                  │
                                         │   SQLite (WAL)  ◀── desk   ▼                  │
                                         │   Telegram ◀── desk     IBKR servers          │
                                         │   EP Desk ◀── desk (EP gappers, float/short)  │
                                         │   Massive ◀── desk (news)                      │
                                         └──────────────────────────────────────────────┘
```

One Python process (the desk) owns the IB connection, the order path, alerts, trails, the audit log and the page's state. The page is a thin client over one WebSocket: it renders state and sends intents. All order rules run on the server.

## Backend (`backend/app`)

| Module | Responsibility |
|---|---|
| `main.py` | FastAPI app: `/api/state`, `/api/audit`, `/api/audit.csv`, `/api/plans`, `/api/chart-timing`, `/api/page-perf`, `/ws`, serves the built page. WebSocket origin check (`DESK_ORIGINS` + Tailscale names). Routes order messages to `Desk.submit`, the rest to `Desk.control` |
| `desk.py` | The desk: mode switching, `submit` (the order path and every guard), previews, settings, trails, custom buttons, alert actions, watchdog loops, Telegram events, reconnect report, state snapshots for the page |
| `hotkeys.py` | Pure order planning, no network: every action → a `Plan` of `Intent`s (orders) and `Modify`s. Sizing (`size_for_risk`), stop levels, tick rounding (`round_up`, `round_down`) |
| `book.py` | The in-memory book (quotes, positions, orders, fills, panes, settings), `make_view` (what a hotkey sees), `fit_sells`, `plan_moves`, `describe_plan` (preview), per-mode settings, `FakeBroker` (demo mode) |
| `ib/client.py` | `IbBroker`, the IB adapter on ib_async: connect, sync, account gate, streams (quotes, depth, tape, bars, PnL), `send` (trusted count, cancel-confirm, count again, place), bracket trim, status/fill/error handlers, reconnect loop, heartbeat |
| `share_count.py` | One trusted share count per symbol: IB's count against the known fills, and when a new count is taken over. Pure |
| `ib/session.py` | Localhost and port-per-mode checks; reconnect backoff |
| `gateway.py` | Paper and live Gateway targets from the environment; start/stop the systemd units; `modes()` for the page |
| `health.py` | Watchdog: `assess` (IB answering, book synced, RTH quote age), `entry_check` (data type, quote age 4:00–20:00), session helpers |
| `alerts.py` | Telegram queue (off the order path), categories, cooldowns, `LIVE ·` tag |
| `price_alerts.py` | Alert storage and evaluation (levels, ORH, % change, RVOL, time), repeat, actions |
| `armed.py` | Armed opening-range entries: storage, which session an arm is for, range levels from 1-min bars |
| `stop_check.py` | After a reconnect: which stops sell more than is held, and which one the desk may cut. Pure |
| `macros.py` | Custom buttons: step validation and descriptions |
| `trail.py` | Trailing stop levels (chandelier, ATR, moving average) |
| `bars.py` | Bar sizes, IB history parameters, daily stats (ADR, ATR, EMAs, 52-week high, breakout age), opening range, pre-market range, demo price paths |
| `calendar.py` | NYSE holidays and early closes, by rule |
| `audit.py` | The audit log: in-memory append, writer thread, CSV export |
| `store.py` | SQLite: settings, lists, panes, drawings, trails, defaults |
| `held.py` | Open date per position (days in trade) |
| `ep_feed.py` | EP gappers from the EP Desk scanner |
| `fundamentals.py` | Float, short interest, sector from EP Desk, once a day per symbol |
| `news.py` | Massive news: history walk-back, polling, storage, per-bar buckets |
| `errors.py` | `DeskError`: a refusal with a message for the trader |

## Frontend (`frontend/src/desk`)

| File | Responsibility |
|---|---|
| `Desk.tsx` | The app: socket, state, layout, hotkey dispatch, `place`/`send` (confirm card, live buys, key-press timing), Connect, Close all dialog, toasts |
| `ChartPane.tsx` | One chart: bars, studies, levels, order lines and drag, drawings, measure, timeframe menu, Pre/Post line |
| `chartExtras.tsx` | Levels and studies menus, RS line, overlays |
| `indicators.ts` | EMA, SMA, VWAP, ATR, Donchian, Keltner on the page |
| `TradePanel.tsx` | Entry planner, manage, trail, ticket, news tabs |
| `ReconcilePanel.tsx` | Reconnect report, share count lines with their two-step confirm, urgent line |
| `BookPanel.tsx` | Positions, orders, fills, tape, depth, Flatten / Close all |
| `Watchlist.tsx`, `watchColumns.ts` | Lists, columns, heat, sorting |
| `AlertsPanel.tsx` | Price alerts, Telegram categories, the chime |
| `Macros.tsx` | Custom buttons editor |
| `Dialogs.tsx` | Settings, hotkey editor, Close all confirm |
| `LogPanel.tsx`, `NewsPanel.tsx` | Audit log and news tabs |
| `LayoutMenu.tsx`, `layout.ts`, `Splitter.tsx`, `fit.tsx`, `sort.tsx` | Layouts, saved layouts, dividers, no-scroll paging (`FitList`) and scrolling book tables (`ScrollList`), click-to-sort table headers |
| `SessionClock.tsx` | New York session clock |
| `keys.ts` | Hotkey catalogue, defaults, chart presets, immediate actions |
| `apply.ts`, `bus.ts`, `types.ts`, `format.ts` | Applying socket updates, pop-out messaging, types, formatting |

## WebSocket protocol

One socket per page at `/ws`. On connect the desk sends a full `snapshot` and the news for the active symbol.

**Page → desk** (every message carries an `id`; the desk answers each with an `ack`):

| `type` | Purpose |
|---|---|
| `order` | A hotkey or button action (`action`, optional `price`, `shares`, `confirmed`, `pressedAt`, `symbol`: the symbol on screen; refused if the desk has moved off it) |
| `manual` | Ticket order (`side`, `qty`, `orderType`, `price`, optional `symbol` as for `order`) |
| `modify` | Move an order's price (`orderId`, `price`) |
| `cancel` | Cancel one order |
| `preview` | Plan an order without sending (no id used up) |
| `symbol`, `pane`, `watch`, `settings`, `trail`, `drawing`, `alert`, `telegram`, `macro`, `arm`, `core`, `alertConfirm`, `epRefresh`, `reconcileAck` | Desk controls |
| `connect`, `disconnect`, `demo` | Mode switching |
| `hello`, `ping` | Resend state, keepalive |
| `newsDetail` | Fetch full articles |

**Desk → page**: `snapshot` (full state), `book` (positions, orders, account, last bars; coalesced to one per 100 ms), `tick` (quotes), `events` (news), `audit` (each new log line), `preview`, `ack` (`ok`, `message`, `latencyUs`).

## Storage

SQLite in WAL mode with `synchronous=normal`, at `backend/data/desk.sqlite`.

| Table / data | Contents |
|---|---|
| settings | Every setting; live per-mode values are prefixed `live.` |
| lists | Watchlists |
| panes | Each chart's bar size, range, extended hours, pinned symbol |
| drawings | Horizontal lines, trendlines, anchored VWAPs per symbol |
| trails | Trailing stop per mode (`account`: demo, paper, live) and symbol |
| price alerts | Alerts and their state; `account` is the mode an alert's action runs in |
| held | Open date per position |
| audit | The audit log |
| news | Massive stories (own connection, worker thread) |
| chart_timings | Chart load times, newest 5,000 (own connection, worker thread) |

## Concurrency

- Everything runs on one asyncio loop. `placeOrder` runs on that loop and is never replayed.
- Orders go through `Desk.lock`: one send at a time, held through the cancel-confirm wait.
- Slow work stays off the order path: the audit writer thread, the news worker thread, snapshot saves every 5 s, daily bars one request at a time, Telegram sends queued.
- IB requests are throttled by ib_async (45 per second).
- **Chart loads never block a socket.** Each WebSocket handles its messages one at a time, so a symbol switch or timeframe change starts the chart loads as background tasks (`IbBroker.start_pane`, `reload_panes(wait=False)`) and returns at once; orders and previews on that socket are never stuck behind IB's history farm. All following charts load in parallel. A landed load calls `on_panes`, and the desk sends full state (book pushes carry only last bars). A newer load for the same chart bumps its generation; the older one drops itself when it lands.
- **Chart requests time out.** ib_async waits 60 s by default and then returns an empty list, which left a chart on "Loading" with no error. The desk asks with `HISTORY_TIMEOUT` (15 s), tries `HISTORY_TRIES` (2) times, then shows "Chart did not load: ..." and the heartbeat asks again every `PANE_RETRY_SECONDS` (30 s). Unknown symbols are not retried. Loads slower than `SLOW_HISTORY_SECONDS` (3 s) are logged with symbol, bar size, span, bar count and seconds (`history ...` in the desk log).
- **Recent charts are cached** (`BAR_CACHE_SECONDS` 10 min, 40 entries, keyed by symbol, bar size, range, ext). Going back to a symbol shows its last bars at once; the fresh load replaces them. Chart bars feed no order logic.

## Background loops

| Loop | Every | Does |
|---|---|---|
| Heartbeat | 1 s | `reqCurrentTime`, round-trip time, revives dead quote streams |
| Price alerts | 1 s | Evaluates alerts on quotes in memory |
| Watch | 5 s | Positions without a stop, feed health, reconnect backstop |
| Trail | 10 s | Raises trailed stops |
| Snapshot | 5 s | Saves positions and orders for the reconnect report |
| Chart timings | 5 s | Stores new chart load times |
| News | 2 min | New stories for the active symbol |

## Tests

`backend/tests`, run with `pytest`. The suite runs on every push (GitHub Actions, `tests.yml`) and on every deploy, in a staging folder on the server before anything is swapped in; a failure stops the deploy with the running desk untouched. `tests/conftest.py` points `DESK_DB` at a fresh temporary database, so no test touches the live data.

| File | Covers |
|---|---|
| `test_desk.py`, `test_features.py` | Hotkey plans, sizing, entries, stops, exits, previews, settings |
| `test_safety_review.py`, `test_review_fixes.py` | Cancel-confirm-replace, shorts, paper-only reconnect, key redaction |
| `test_live.py` | Live account gate, ports per mode, live guard, per-mode settings |
| `test_order_races.py` | Bracket trim, position recount, double press |
| `test_audit_fixes.py` | IBKR API audit fixes: GTC stops, add-to-position stops, data checks, rejections, rounding, timing, kill switch, Close all confirm |
| `test_gateway.py` | Mode switching, unit start/stop, resume after restart |
| `test_watchdog.py` | Heartbeat, stale quotes, hotkey validation |
| `test_chart_load.py` | Parallel chart loads, timeout and retry, cache, symbol switch never waits |
| `test_guard_audit.py` | Kill switch, audit log |
| `test_drag_stop.py`, `test_stop_session.py` | Stop drags, stop trigger hours |
| `test_price_alerts.py`, `test_macros.py` | Alerts and custom buttons |
| `test_armed.py` | Armed opening-range entries: arming, sending, skips, cancels, restarts |
| `test_move_stop.py` | Stops move in place: refusals, late answers, part fills, drops, several stops, stops from other apps |
| `test_stop_check.py` | After every reconnect: stops larger than the position, with rejections, late answers, drops and other apps' orders |
| `test_calendar.py`, `test_context.py`, `test_news.py`, `test_ops.py` | Calendar, daily context, news, server ops |

## Page performance

The server sends at most one book push per 100 ms (`PUSH_DELAY`), and every push re-renders the desk. Keeping that cheap:

- **History work is keyed to new bars, not ticks.** A tick only changes the forming bar. In `ChartPane`, anything computed over the whole history (bar dates, news buckets, the bar lookup for the legend, price-label width, RS leads) is keyed to `timesKey` (symbol, bar size, bar count, first and last bar time) and the forming bar is folded in separately. RS leads recheck only the forming bar on a tick (`rsLeads(..., from)`).
- **Formatters are built once.** `Intl.DateTimeFormat` / `NumberFormat` construction is slow; `money`, `nyParts` and `barDays` reuse module-level formatters, and `barDays` caches each bar time's date. Intraday VWAP compares UTC day numbers instead of building a date string per bar.
- **Nothing forces a layout per update.** The Settings dialog's viewport readout (which measures the page) runs only while the dialog is open.
- **Hidden phone tabs pause.** `Frozen` skips re-rendering the charts, Book, Trade and Lists while their phone tab is not on screen; the part catches up in one render when shown. Data keeps arriving and server-side monitoring is unaffected.
- `SessionClock` is memoised; it keeps its own one-second clock.

Measured on the demo book at 10 updates/s (`DESK_DEMO_TICK=0.1`), headless Chrome, 20 s: desktop script time 77 → 52 ms/s; at 4× CPU throttle 419 → 281 ms/s with dropped frames (> 33 ms) 112 → 43; phone at 4× 353 → 161 ms/s, dropped frames 35 → 0. Phone Book/Trade/Lists tabs cost about half what they did. What remains is mostly the chart library painting its series, about once per update per chart.
