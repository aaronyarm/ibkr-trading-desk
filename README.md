<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/readme/logo-dark.svg">
    <img src=".github/assets/readme/logo-light.svg" alt="desk" width="220">
  </picture>
</p>

<h3 align="center">A fast, keyboard-driven trading desk for Interactive Brokers</h3>

<p align="center">
  Every order rule enforced on the server.<br>
  Runs beside IB Gateway, reached over Tailscale from a PC or an iPhone. Paper or live.
</p>

<p align="center">
  <a href="docs/FEATURES.md"><b>Features</b></a> ·
  <a href="docs/HOTKEYS.md"><b>Hotkeys</b></a> ·
  <a href="docs/ORDER_SAFETY.md"><b>Order safety</b></a> ·
  <a href="docs/LIVE_TRADING.md"><b>Live trading</b></a> ·
  <a href="docs/OPERATIONS.md"><b>Operations</b></a> ·
  <a href="docs/ARCHITECTURE.md"><b>Architecture</b></a> ·
  <a href="CHANGELOG.md"><b>Changelog</b></a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3-3776AB?logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/React-18-61DAFB?logo=react&logoColor=black" alt="React">
  <img src="https://img.shields.io/badge/TypeScript-3178C6?logo=typescript&logoColor=white" alt="TypeScript">
  <img src="https://img.shields.io/badge/Vite-646CFF?logo=vite&logoColor=white" alt="Vite">
  <img src="https://img.shields.io/badge/SQLite-WAL-003B57?logo=sqlite&logoColor=white" alt="SQLite">
  <img src="https://img.shields.io/badge/Interactive_Brokers-ib__async-D71920" alt="Interactive Brokers">
  <img src="https://img.shields.io/badge/Tailscale-242424?logo=tailscale&logoColor=white" alt="Tailscale">
  <a href="https://github.com/aaronyarm/ibkr-trading-desk/actions/workflows/tests.yml"><img src="https://github.com/aaronyarm/ibkr-trading-desk/actions/workflows/tests.yml/badge.svg?branch=main" alt="Tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-AGPL--3.0-blue" alt="Licence: AGPL-3.0"></a>
</p>

<p align="center">
  <img src=".github/assets/readme/hero.webp" alt="The desk in demo mode: watchlist, daily and 5-minute charts with stop, average cost and opening-range levels, the positions book, and the trade panel" width="100%">
</p>

> [!NOTE]
> A personal tool, built for one trader and one IBKR account. It is not affiliated with Interactive Brokers, and nothing here is financial advice. If you run it against your own account, the risk is yours.

## Features

**Entries**
- **Opening-range breakouts.** ORH 1-minute and 5-minute stop-limits, armed before the open and sent by the desk once the range is set.
- **Risk-sized buys.** 1R and ½R buys with a low-of-day, midpoint, 3-day-low or %-of-price stop. Size comes from 1R = capital × risk %, capped by position %, shares and dollars.
- **More ways in.** $10-risk buys, freeroll adds, market-on-open buys and open tests.

**Stops and exits**
- **Protective stops.** Low of day, midpoint, 3-day low, breakeven, 10/20 EMA, or drag the line on the chart. GTC, with a choice of trigger hours.
- **Trailing stops.** Chandelier, ATR and moving average.
- **Scale out.** Sell 20, 33, 50 or 70%, trim at a clicked price, flatten, or close all (typed confirm).

**Charts**
- **One, two or four charts.** Each follows the desk or is pinned to a symbol. 1-minute to monthly, extended hours, pop-out windows and crosshair sync.
- **Studies and levels.** EMAs, SMA, VWAP and anchored VWAP, Donchian, Keltner, opening range, prior-day and premarket levels, 52-week high, RS line vs SPY.
- **Your trades on the chart.** Fills, stops, average cost, and news markers with sentiment.

**Automation**
- **Custom buttons.** Step lists with their own hotkeys, such as "sell 33% and move the stop to cost".
- **Alerts that can act.** Price alerts can run an entry or an exit, with an ask-first card when you want one.
- **Every hotkey remappable.** DAS-style layout by default.

**Safety and monitoring**
- **Server-side guards.** Size caps, a daily kill switch, live and fresh quotes for entries, a live confirm and live caps, double-press block, and tick rounding in the safe direction.
- **Watchdog.** IB heartbeat and quote age, reconnect with resync, and a report of what changed while the link was down.
- **Telegram.** Fills, stop hits, rejections, alerts, unprotected positions, Gateway drops, stale feed and kill switch.
- **Audit log.** Every request, refusal, send, status change, fill and timing, with CSV export.

<table>
  <tr>
    <td width="50%"><img src=".github/assets/readme/four-charts.webp" alt="Four charts: the active symbol on daily and 5-minute, with SPY and QQQ pinned"></td>
    <td width="50%"><img src=".github/assets/readme/entry.webp" alt="The entry panel: a 1R buy with a low-of-day stop, previewed at 104 shares"></td>
  </tr>
  <tr>
    <td align="center"><b>Four charts</b><br><sub>The active symbol on two timeframes, with SPY and QQQ pinned</sub></td>
    <td align="center"><b>Entry and order preview</b><br><sub>Size, stop and risk worked out before anything is sent</sub></td>
  </tr>
</table>

<table>
  <tr>
    <td width="32%"><img src=".github/assets/readme/phone.webp" alt="The desk on an iPhone: chart view with chart tabs and a bottom bar for Chart, Trade, Book and Lists"></td>
    <td>
      <h3>On the phone</h3>
      <p>The same desk on an iPhone, over Tailscale. Chart, Trade, Book and Lists sit in a bottom bar, and every server-side rule applies exactly as it does on the PC.</p>
      <p>A second device never gets a shortcut: orders from the phone pass the same caps, kill switch and live confirm.</p>
    </td>
  </tr>
</table>

## Order safety

The order rules live on the server, not in the page. A button, a hotkey, an alert and a second device all reach the same checks. The desk never sees your IBKR password.

| Before a buy is sent | Rule |
|---|---|
| **Size caps** | Shares at or under max shares, and shares × price at or under max order value |
| **Position cap** | A risk buy never builds a position over max position % of capital |
| **Stop below entry** | The stop must be above zero, below the ask and below the last |
| **Prices present** | No bid, ask, last or day range means refused, never guessed |
| **Kill switch** | Daily loss in R or losing-trade count hit means no buys until the next New York day. The lock latches, per mode |
| **IB health** | Missed heartbeats, or a book that is not synced, means no buys |
| **Live and fresh data** | Delayed or frozen data, or a stale quote for the symbol bought, means no buys |
| **Live confirm and cap** | On live, a buy needs the red confirm card and must fit the live caps |
| **Double press** | The same buy within the double-press window is refused |

Sells stay inside the position and use cancel-confirm-replace. See [docs/ORDER_SAFETY.md](docs/ORDER_SAFETY.md) for the full order path, the rules for stops and sells, and the known limits.

## Tech stack

- **Backend:** Python 3, FastAPI, uvicorn, [ib_async](https://github.com/ib-api-reloaded/ib_async), SQLite (WAL), httpx
- **Frontend:** React, TypeScript, Vite, TradingView [lightweight-charts](https://github.com/tradingview/lightweight-charts)
- **Broker:** IB Gateway under [IBC](https://github.com/IbcAlpha/IBC) and Xvfb, one systemd unit per mode
- **Server:** Ubuntu VM, systemd, polkit, Tailscale serve and a cloud firewall
- **Integrations:** Telegram bot, Massive news, EP Desk scanner

## Quick start

**Use it.** Open the desk's Tailscale address on the PC or iPhone, press **Connect**, and pick **Paper** or **Live**. On Live, type `LIVE` and approve the login in IBKR Mobile.

**Run it locally.** Until you connect, the desk shows a demo book whose orders never leave the machine.

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m pytest
.\.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8787

cd ..\frontend
npm install
npm run dev        # http://127.0.0.1:5173
```

**Deploy a change** from Git Bash, with everything committed:

```bash
tools/deploy_server.sh
```

See [docs/OPERATIONS.md](docs/OPERATIONS.md) for the server, the environment and the Gateway setup.

## Project structure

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

## Documentation

| Document | What it covers |
|---|---|
| [Features](docs/FEATURES.md) | Every feature: modes, charts, watchlists, entries, stops, exits, trails, custom buttons, alerts, Telegram, news, settings, phone |
| [Hotkeys](docs/HOTKEYS.md) | Every hotkey, its default, and how to remap it |
| [Order safety](docs/ORDER_SAFETY.md) | The order path and every rule that protects it, with known limits |
| [Live trading](docs/LIVE_TRADING.md) | Real money: switching on, the live guard, 2FA and troubleshooting (including IB error 437) |
| [Operations](docs/OPERATIONS.md) | Server, environment, deploy, timers, backups, network, recovery and local development |
| [Architecture](docs/ARCHITECTURE.md) | Modules, WebSocket protocol, storage, concurrency and tests |
| [Changelog](CHANGELOG.md) | Every change to date, by day, with commits |

## Important

- **Close all sells everything**, including long-term holdings on the live account. You must type `Close all` to send it.
- **Orders placed in DAS, TWS or IBKR Mobile are not visible to the desk.** Manage a DAS position in DAS.
- **Credentials live only in the IBC config files on the server**, typed by the account holder.

## Security

Please report a vulnerability privately. See [SECURITY.md](SECURITY.md).

## Licence

[AGPL-3.0](LICENSE).
