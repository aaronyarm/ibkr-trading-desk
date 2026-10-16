# Desk

A local long-only trading desk for Interactive Brokers paper trading. It talks to IB Gateway on this PC. It never sees your IBKR password.

Until you connect, the screen is a demo book. Orders there do not leave the machine. Paper ports are `4002` (Gateway) and `7497` (TWS). Live ports are refused.

## Run

From `backend`:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m pytest
.\.venv\Scripts\python -m uvicorn app.main:app --port 8787
```

From `frontend`:

```powershell
npm install
npm run dev
```

The page talks to the desk at `http://127.0.0.1:8787`. Open http://127.0.0.1:5173

In Gateway, enable socket clients, set the paper port to 4002, trust `127.0.0.1`, and leave Read-Only API off. Then pick Paper and press Connect in the header. The port comes from `DESK_PAPER_PORT` (default 4002).

To run on other ports, start the backend with `DESK_ORIGINS=http://127.0.0.1:<page port>` and the page with `VITE_DESK=127.0.0.1:<desk port>`. The socket refuses pages from any other origin, so a random website cannot place orders.

The desk also refuses a Gateway login whose account is not a paper account (`DU…` / `DF…`), even on a paper port.

## Server (Hetzner)

The desk can run on a server beside IB Gateway. `deploy/hetzner` holds what that needs:

- `ibgateway-paper.service` runs Gateway under IBC and Xvfb as user `ibgw`. It is not started at boot.
- `desk.service` runs the desk as user `desk` on `127.0.0.1:8787`, reading `/opt/desk/desk.env` (`MASSIVE_API_KEY`, `DESK_ORIGINS`, `DESK_PAPER_UNIT`, `DESK_PAPER_HOST`, `DESK_PAPER_PORT`, `DESK_PAPER_CLIENT_ID`).
- `50-desk-gateway.rules` lets the `desk` user start, stop and restart that one unit, and nothing else.
- `paper.ini.template` becomes `/opt/ibc/paper.ini` (owner `ibgw`, mode 600). The paper username and password go there and nowhere else. The desk never reads them.

`tailscale serve --bg --https=8443 http://127.0.0.1:8787` publishes the page on the tailnet only. The firewall allows SSH and Tailscale; Gateway's API port is never public and refuses anything but localhost.

Connect asks for Paper or Live, not a port. Live is shown but refused until paper QA is done. With `DESK_PAPER_UNIT` set, Connect starts Gateway and waits up to 150 s for its login; Disconnect stops it, so it stays logged out until the next Connect. If the desk or the server restarts while connected, the desk starts Gateway and connects again. Gateway restarts itself daily at 06:00 UTC to keep the login all week.

## Trading tools

- Two charts: daily (10/20 EMA, 50 SMA) and 5 min (9 EMA, VWAP, opening range lines). F1 – F7 change the focused chart.
- Risk per trade: Settings shows your live balance (net liquidation from IB, or the demo book). Set a trading capital (0 = the whole balance) and a risk %; 1R = capital × %. Capital never counts for more than the balance. Example: balance $100K, capital $10K, 1% → 1R = $100.
- Breakout entries: F8 / F9 buy a stop-limit one cent over the 1 / 5 min opening range high, with a stop under the low of day attached, sized to 1R. The risk keys buy 1R or ½R with the stop under the low or the midpoint. A risk buy never holds more than the max position % of trading capital (Settings, default 25%, 100 = no cap), so with a wide stop it can risk less than 1R; the preview shows the real R before you send.
- Orders tab: Open shows every working order with a Cancel button and Cancel all; Done today shows filled and cancelled orders. Symbols with open orders carry a count badge in the watchlist and positions.
- Stops: low, cost, midpoint, daily 10 / 20 EMA (Alt+1 / Alt+2), or drag a line on the chart.
- Trailing stops per symbol: chandelier (highest high of N days minus k × ATR), ATR (last minus k × ATR) or a moving average (EMA or SMA, with an optional ATR cushion). A trail checks every 10 seconds and only ever raises the stop.
- Hover any order button to see shares, value, risk in dollars and R, and stop distance against ADR. Turn on "Confirm before sending" in Settings to review every order first (Enter sends, Esc drops). Flatten, panic and cancel never wait.
- Watchlist columns: ADR %, RVOL and distance from the 52-week high. Click a header to sort.
- Press ? for the full key list.

## Stops

Every stop is one of three levels, one cent under: the low of day, half the day's range, or the lowest low of the last 3 sessions (today included). The Stop keys place them; the 1R and ½R entry keys come in all three; and the ORH stop selector in the Entry group picks which one ORH entries use.

## Watchdog

In paper, the desk asks IB the time every second and watches the active symbol's quotes. If IB misses 3 beats, or the quotes go 15 seconds without an update during the regular session, a red banner names the problem and new entries are refused until it clears. Sells, stops and cancels always go out. The status tooltip shows the IB round trip, the quote age, and how long IB took to acknowledge the last order (median of the last 50); every order's IB acknowledgement time is in the Log tab.

## After a reconnect or restart

The desk saves what it sees in the account every few seconds. After the Gateway drops and comes back, or after the desk restarts and connects again, it compares that with what IB reports and lists every difference: positions that changed, orders that filled or were cancelled while away, and orders placed outside the desk. The list stays up until you dismiss it, and each line is in the Log tab.

## Hotkeys

Press ? (or the keyboard icon) to remap any key: click a key, press the new combination, Save. Backspace clears one, ↺ puts one back, Reset all returns to the DAS layout. A key taken from another action moves and the other is left unassigned. The map is saved with the settings. Chrome keeps some combinations (Ctrl+1 – Ctrl+9, F11 and a few more) in a normal tab; the editor marks them, and they work when the desk runs as an app window.

## Chart lines

PageDown puts a horizontal line at the crosshair; drag it to move it. T (or the pen button) draws a trendline: click two points. Double-click any line to delete it; the bin button deletes all of a symbol's lines. Horizontal lines show on every chart, trendlines on the timeframe they were drawn on. Lines are saved per symbol. The crosshair follows between the two charts: hovering a 5 min bar marks its day on the daily chart, and hovering a day marks that day's first bar on the 5 min chart when it is in range. The chart under the mouse takes the chart keys.

## Saved layouts and pop-outs

The bookmark button in the top bar saves the current layout under a name (chart count and arrangement, panel sizes, each chart's timeframe) and applies a saved one. The pop-out button on a chart opens it in its own window for a second monitor; it follows the desk's symbol and answers chart keys only, never order keys.

## Kill switch

Settings has two limits: the most you may lose in a day, in R, and the most losing trades in a day. A limit of 0 is off. Once either one is hit, every key or ticket that buys is refused until the next New York day, and the header says why. Sells, stops, cancels, flatten and panic always work.

## Audit log

Every order request, refusal, send, IB status change, fill, realized P&L, trail move, settings change and Gateway connect or drop goes into the `audit` table in `backend/data/desk.sqlite`. The Log tab shows it live; Export CSV downloads it (`/api/audit.csv?day=YYYY-MM-DD` for one day). Each paper send records the time from the request arriving to the order being written to IB.

Logging never waits on the disk: an entry is appended in memory and a writer thread stores it within a quarter second. A hard crash can lose at most that last quarter second of log lines; it cannot slow or block an order.

## Speed

Run `.\.venv\Scripts\python -m tools.bench_orders` from `backend` to time the order path. On this machine, with a file-backed store: p50 0.08 ms, p99 0.17 ms from request to the book change. The only deliberate wait is on a sell that replaces a resting stop: the desk waits for IB to confirm the old stop is cancelled (it stops waiting as soon as IB confirms, at most 2 s). If IB has not confirmed by then, or the old stop filled while it was being cancelled, the sell is refused rather than sent, so the old stop and the new sell can never both fill into a short.

## Paper smoke test

With IB Gateway running in paper, from `backend`:

```powershell
.\.venv\Scripts\python -m tools.smoke_paper              # read only
.\.venv\Scripts\python -m tools.smoke_paper --orders     # also places and cancels far-away 1-share orders
```

It uses client id 9 so it does not clash with a running desk, and refuses anything but a paper account.

## Layout

The chart header shows the timeframe (for example `5m · 5D`); click it for presets (1m, 5m, 15m, 1h, 4h, D, W, M), any bar size and range, and Extended hours on intraday charts. Pre- and post-market bars draw dimmed. Charts re-fit when the layout changes.

The buttons in the top bar switch between one chart, two side by side, or two stacked, and show or hide the order panel and the bottom panel. Drag any divider to resize: between the charts, the charts and the order panel, the charts and the bottom panel, and the watchlist. Double-click a divider to reset it. The ⤢ button on a chart, or a double-click on its header, shows only that chart. The layout is kept in this browser.

## News

Charts show news from Massive (`/v2/reference/news`). Set `MASSIVE_API_KEY` in the environment; on Windows the desk also reads it from your user environment variables. Each marker sits on the bar its stories came out in (or the next bar, when they came out while the market was closed). It is coloured by Massive's own sentiment for the ticker: green positive, red negative, grey neutral, amber when Massive scored the stories on that bar both ways, blue when it gave no score. Hover a bar for the headlines and Massive's reasoning. Click it to open those stories in the News tab, where each headline links to the article and jumps the chart to its bar.

The News chip on each chart shows all stories, positive only, negative only, or hides the markers. Markers start hidden; N toggles them on the focused chart.

Earnings are not shown. Massive's earnings data is not on the current plan, and the desk does not guess dates.

Chrome may keep Ctrl+1 – Ctrl+9 for switching tabs. If those hotkeys do nothing, open the desk in its own window: `chrome --app=http://127.0.0.1:5173`.

## Orders

Hotkeys and buttons share one socket message. Holding a key sends one order. If the socket or Gateway drops, new orders are refused and nothing is retried. A drag on a stop sends one modify when you release it.
