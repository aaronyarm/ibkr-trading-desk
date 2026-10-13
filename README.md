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

## Orders

Hotkeys and buttons share one socket message. Holding a key sends one order. If the socket or Gateway drops, new orders are refused and nothing is retried. A drag on a stop sends one modify when you release it.
