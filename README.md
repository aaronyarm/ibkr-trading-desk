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
- Breakout entries: F8 / F9 buy a stop-limit one cent over the 1 / 5 min opening range high, with a stop under the low of day attached. Size is 1R from Settings.
- Stops: low, cost, midpoint, daily 10 / 20 EMA (Alt+1 / Alt+2), or drag a line on the chart.
- Trailing stops per symbol: chandelier (highest high of N days minus k × ATR), ATR (last minus k × ATR) or a moving average (EMA or SMA, with an optional ATR cushion). A trail checks every 10 seconds and only ever raises the stop.
- Hover any order button to see shares, value, risk in dollars and R, and stop distance against ADR. Turn on "Confirm before sending" in Settings to review every order first (Enter sends, Esc drops). Flatten, panic and cancel never wait.
- Watchlist columns: ADR %, RVOL and distance from the 52-week high. Click a header to sort.
- Press ? for the full key list.

Chrome may keep Ctrl+1 – Ctrl+9 for switching tabs. If those hotkeys do nothing, open the desk in its own window: `chrome --app=http://127.0.0.1:5173`.

## Orders

Hotkeys and buttons share one socket message. Holding a key sends one order. If the socket or Gateway drops, new orders are refused and nothing is retried. A drag on a stop sends one modify when you release it.
