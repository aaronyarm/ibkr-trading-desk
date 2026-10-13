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

In Gateway, enable socket clients, set the paper port to 4002, trust `127.0.0.1`, and leave Read-Only API off. Then use Connect paper in the header.

To run on other ports, start the backend with `DESK_ORIGINS=http://127.0.0.1:<page port>` and the page with `VITE_DESK=127.0.0.1:<desk port>`. The socket refuses pages from any other origin, so a random website cannot place orders.

The desk also refuses a Gateway login whose account is not a paper account (`DU…` / `DF…`), even on a paper port.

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

## Kill switch

Settings has two limits: the most you may lose in a day, in R, and the most losing trades in a day. A limit of 0 is off. Once either one is hit, every key or ticket that buys is refused until the next New York day, and the header says why. Sells, stops, cancels, flatten and panic always work.

## Audit log

Every order request, refusal, send, IB status change, fill, realized P&L, trail move, settings change and Gateway connect or drop goes into the `audit` table in `backend/data/desk.sqlite`. The Log tab shows it live; Export CSV downloads it (`/api/audit.csv?day=YYYY-MM-DD` for one day). Each paper send records the time from the request arriving to the order being written to IB.

Logging never waits on the disk: an entry is appended in memory and a writer thread stores it within a quarter second. A hard crash can lose at most that last quarter second of log lines; it cannot slow or block an order.

## Speed

Run `.\.venv\Scripts\python -m tools.bench_orders` from `backend` to time the order path. On this machine, with a file-backed store: p50 0.08 ms, p99 0.17 ms from request to the book change. The only deliberate wait is on a sell that replaces a resting stop: the desk waits for IB to confirm the old stop is cancelled (it stops waiting as soon as IB confirms, at most 0.4 s), so the old stop and the new sell can never both fill into a short.

## Paper smoke test

With IB Gateway running in paper, from `backend`:

```powershell
.\.venv\Scripts\python -m tools.smoke_paper              # read only
.\.venv\Scripts\python -m tools.smoke_paper --orders     # also places and cancels far-away 1-share orders
```

It uses client id 9 so it does not clash with a running desk, and refuses anything but a paper account.

## Layout

The chart header shows the timeframe (for example `5m · 5D`); click it for presets (1m, 5m, 15m, 1h, D, W, M), any bar size and range, and Extended hours on intraday charts. Pre- and post-market bars draw dimmed. Charts re-fit when the layout changes.

The buttons in the top bar switch between one chart, two side by side, or two stacked, and show or hide the order panel and the bottom panel. Drag any divider to resize: between the charts, the charts and the order panel, the charts and the bottom panel, and the watchlist. Double-click a divider to reset it. The ⤢ button on a chart, or a double-click on its header, shows only that chart. The layout is kept in this browser.

## News

Charts show news from Massive (`/v2/reference/news`). Set `MASSIVE_API_KEY` in the environment; on Windows the desk also reads it from your user environment variables. Each marker sits on the bar its stories came out in (or the next bar, when they came out while the market was closed). It is coloured by Massive's own sentiment for the ticker: green positive, red negative, grey neutral, amber when Massive scored the stories on that bar both ways, blue when it gave no score. Hover a bar for the headlines and Massive's reasoning. Click it to open those stories in the News tab, where each headline links to the article and jumps the chart to its bar.

The News chip on each chart shows all stories, positive only, negative only, or hides the markers. N toggles markers on the focused chart.

Earnings are not shown. Massive's earnings data is not on the current plan, and the desk does not guess dates.

Chrome may keep Ctrl+1 – Ctrl+9 for switching tabs. If those hotkeys do nothing, open the desk in its own window: `chrome --app=http://127.0.0.1:5173`.

## Orders

Hotkeys and buttons share one socket message. Holding a key sends one order. If the socket or Gateway drops, new orders are refused and nothing is retried. A drag on a stop sends one modify when you release it.
