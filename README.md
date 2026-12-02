# Desk

A fast, keyboard-driven, long-only trading desk for Interactive Brokers, built for swing and breakout trading (Stockbee / Qullamaggie style entries, partial sells, tight stops). It runs on a server beside IB Gateway, is reached over Tailscale from a PC or an iPhone, and trades the IBKR **paper** account or the **live** account.

The order rules live on the server: every buy carries a protective stop, every sell stays inside the position, and nothing a button, hotkey, alert or second device sends can skip a check. The desk never sees your IBKR password.

> **Status (2026-10-16):** paper and live both running on the server. Live passed a read-only check and a first 1-share round trip. 330 backend tests (2026-12-02).

## Documentation

| Document | What it covers |
|---|---|
| [docs/FEATURES.md](docs/FEATURES.md) | Every feature: modes, charts, watchlists, entries, stops, exits, trails, custom buttons, alerts, Telegram, news, settings, phone |
| [docs/HOTKEYS.md](docs/HOTKEYS.md) | Every hotkey and its default, and how to remap |
| [docs/ORDER_SAFETY.md](docs/ORDER_SAFETY.md) | The order path and every rule that protects it; known limits |
| [docs/LIVE_TRADING.md](docs/LIVE_TRADING.md) | Real money: switching on, the live guard, 2FA, troubleshooting (incl. IB error 437) |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | Server, environment, deploy, timers, backups, network, recovery, local development |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Modules, WebSocket protocol, storage, concurrency, tests |
| [CHANGELOG.md](CHANGELOG.md) | Every change to date, by day, with commits |

## At a glance

**Trading**
- Entries: ORH 1/5 min breakout stop-limits (armed before the open, sent by the desk when the range is set), 1R and ½R buys with low-of-day, midpoint, 3-day-low or % of price stops, $10-risk buys, freeroll adds, market-on-open buys, open tests. Sized from 1R = capital × risk %, capped by position %, shares and dollars.
- Stops: low of day, midpoint, 3-day low, breakeven, 10/20 EMA, drag on the chart; GTC, with a choice of trigger hours. Trailing stops: chandelier, ATR, moving average.
- Exits: sell 33/50/70%, flatten, trim at a clicked price, cancel, cancel all except stops, Close all (typed confirm).
- Custom buttons (step lists with hotkeys) and alerts that can act (with an ask-first card).
- Every hotkey remappable; DAS layout by default.

**Charts**
- One, two or four charts; each follows the desk or is pinned. 1m to monthly, presets including 4h, extended hours.
- EMAs, SMA, VWAP, anchored VWAP, Donchian, Keltner, volume average, opening range, prior-day and premarket levels, 52-week high, RS line vs SPY, your own fills and stops, news markers with sentiment.
- Pre/Post price line on daily charts, horizontal and trend lines, measure tool, crosshair sync, pop-out windows.

**Safety and monitoring**
- Server-side guards: size caps, kill switch, live and fresh quotes for entries, live confirm and cap, double-press block, cancel-confirm-replace for sells, fresh position count, tick rounding in the safe direction, bracket trim on partial fills, separate stops when adding.
- Watchdog (IB heartbeat, quote age), reconnect with resync and a report of what changed, loud rejections.
- Telegram: fills, stop hits, rejections, alerts, unprotected positions, Gateway drops, stale feed, kill switch.
- Audit log of every request, refusal, send, status, fill and timing, with CSV export.

## Quick start

**Use it**: open the desk's Tailscale address on the PC or iPhone, press **Connect**, pick **Paper** or **Live**. On Live, type `LIVE` and approve the login in IBKR Mobile.

**Deploy a change** (from Git Bash, everything committed):

```bash
tools/deploy_server.sh
```

**Run locally**:

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m pytest
.\.venv\Scripts\python -m uvicorn app.main:app --port 8787

cd ..\frontend
npm install
npm run dev        # http://127.0.0.1:5173
```

Until you connect, the desk shows a demo book whose orders never leave the machine. See [docs/OPERATIONS.md](docs/OPERATIONS.md) for the server, environment and Gateway setup.

## Stack

- **Backend**: Python 3, FastAPI, uvicorn, [ib_async](https://github.com/ib-api-reloaded/ib_async), SQLite (WAL), httpx.
- **Frontend**: React, TypeScript, Vite, TradingView lightweight-charts.
- **Broker**: IB Gateway under [IBC](https://github.com/IbcAlpha/IBC) and Xvfb, one systemd unit per mode.
- **Server**: Hetzner Cloud VM (Ubuntu), systemd, polkit, Tailscale serve, Hetzner Cloud Firewall.
- **Integrations**: Telegram bot, Massive news, EP Desk scanner.

## Repository layout

```
backend/
  app/            desk service (see docs/ARCHITECTURE.md)
  tests/          pytest suite, run on every deploy
  tools/          bench_orders.py, smoke_paper.py
frontend/
  src/desk/       the page
deploy/hetzner/   systemd units, timers, polkit rule, IBC templates, watchdog and backup scripts
docs/             documentation
tools/            deploy_server.sh, pull_backup.ps1
```

## Important

- **Long only.** The desk never opens a short on purpose; its rules exist to stop one by accident.
- **Close all sells everything**, including long-term holdings on the live account. It needs `Close all` typed to send.
- **Orders placed in DAS, TWS or IBKR Mobile are not visible to the desk.** Manage a DAS position in DAS.
- Credentials live only in the IBC config files on the server, typed by the account holder.
