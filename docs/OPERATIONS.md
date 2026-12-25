# Operations

Running, deploying, monitoring and recovering the desk on the server.

## Where it runs

| Piece | Where |
|---|---|
| Server | Hetzner Cloud VM, SSH alias `hetzner-sa` (Ubuntu, kernel 6.8) |
| Desk | `/opt/desk`, systemd `desk.service`, user `desk`, `127.0.0.1:8787` |
| Page | Served by the desk itself (built Vite bundle in `frontend/dist`) |
| Access | Tailscale only: `tailscale serve --bg --https=8443 http://127.0.0.1:8787` → `https://<server>.<tailnet>.ts.net:8443` |
| IB Gateway | IBC under Xvfb as user `ibgw`; `ibgateway-paper.service` / `ibgateway-live.service`. Started and stopped by the desk, never at boot |
| Database | `/opt/desk/backend/data/desk.sqlite` (SQLite, WAL): settings, lists, drawings, trails, alerts, audit log, news |
| Secrets | `/opt/desk/desk.env` (root, 600). IB logins in `/opt/ibc/paper.ini` and `/opt/ibc/live.ini` (ibgw, 600) |

Other services on the same server (EP Desk, the SA and EP bots, the cycling coach) are separate and are never touched by a desk deploy.

## Environment (`/opt/desk/desk.env`)

| Variable | Purpose | Default |
|---|---|---|
| `DESK_ORIGINS` | Page origins the WebSocket accepts | Local dev origins |
| `DESK_PAPER_UNIT` | systemd unit the desk starts for Paper | — (then Connect expects a running Gateway) |
| `DESK_PAPER_HOST` / `PORT` / `CLIENT_ID` | Paper Gateway socket | `127.0.0.1` / `4002` / `1` |
| `DESK_LIVE_UNIT` | Live Gateway unit. Live is off without it | — |
| `DESK_LIVE_ACCOUNT` | The one account live may trade. Live is off without it | — |
| `DESK_LIVE_HOST` / `PORT` / `CLIENT_ID` | Live Gateway socket | `127.0.0.1` / `4001` / `1` |
| `DESK_TELEGRAM_TOKEN` / `DESK_TELEGRAM_CHAT` | Telegram bot and chat | Off without them |
| `DESK_EP_URL` | EP Desk scanner `/api/movers`, for the EP gappers list | Off without it |
| `MASSIVE_API_KEY` | Massive news | News off without it |
| `DESK_DB` | Database path | `backend/data/desk.sqlite`. The test suite sets its own temporary file |

Never print or `cat` this file; it holds the bot token and API keys. To add a line, append it (`echo "KEY=value" >> /opt/desk/desk.env`) and restart the desk.

## Deploy

From Git Bash on the PC, at the repo root, with everything committed:

```bash
tools/deploy_server.sh
```

It:
1. refuses to run with uncommitted changes in `backend`, `frontend/src` or `deploy` (the server gets `HEAD`);
2. refuses during market hours (9:25 New York to 5 minutes after the close, on a trading day, from `app.calendar`) and while an armed entry is `sending` or `working`. `DESK_DEPLOY_FORCE=1 tools/deploy_server.sh` deploys anyway;
3. builds the page and ships the code and the page;
4. unpacks both into `/opt/desk/.stage`, builds a new Python environment in `/opt/desk/venvs` if the requirements changed, and runs the full test suite there as the `desk` user. The running desk's packages are never changed. A failure prints the last 30 lines and stops: the running desk's files are never touched;
5. saves the running code and page to `/opt/desk/.rollback/previous.tgz`, then replaces `backend/app`, `backend/tests` and `backend/tools` whole (a module deleted in the repo is gone on the server too), swaps the page in, and points `backend/.venv` (a link) at the environment that was tested. Only that one and the rollback copy's are kept;
6. refreshes the systemd units, timers and the polkit rule (`ibgateway-live.service` is installed by hand, once, on purpose);
7. resets ownership (`desk` owns only what it runs; `desk.env` stays root's, 600);
8. restarts **only** the desk and checks it answers.

**Roll back**: `tar -xzf /opt/desk/.rollback/previous.tgz -C /opt/desk && systemctl restart desk` on the server. A rollback restores the code and its Python packages, not the database: a schema change stays. In particular, desks before 2026-12-02 cannot save or clear a trail once the `trails` table has its `account` column (the rest of the desk runs). Roll forward instead, or restore last night's database backup.

The Gateway is not restarted. The desk reconnects to the running Gateway within seconds and re-checks the account.

## Units and timers

| Unit | What | When |
|---|---|---|
| `desk.service` | The desk | At boot; restarts on failure |
| `ibgateway-paper.service` | Paper Gateway (IBC) | Started by the desk on Connect |
| `ibgateway-live.service` | Live Gateway (IBC) | Started by the desk on Connect live |
| `desk-watch.timer` → `desk-watch.sh` | Telegram if the desk stops answering (asks again after 30 s) or a Gateway unit hit its start limit | Every 2 minutes, from 3 minutes after boot |
| `desk-backup.timer` → `desk-backup.sh` | Consistent copy of the database to `/var/backups/desk`, 14 days kept | Daily, 05:30 UTC |

Both Gateway units give up after 3 failed starts in 10 minutes, so a wrong password never hammers IB's login server. The polkit rule `50-desk-gateway.rules` lets the `desk` user start, stop and restart those two units and nothing else.

## Backups

- **Server**: nightly at 05:30 UTC, `/var/backups/desk/desk-YYYY-MM-DD.sqlite` (private, 700), 14 days.
- **PC**: Windows task `DeskBackupPull` runs `tools/pull_backup.ps1` daily; copies `latest.sqlite.gz` to `%USERPROFILE%\Backups\desk`, keeps 30.
- **Hetzner**: server-level Backups are enabled in the Hetzner console.

Restore: stop the desk, copy a backup over `/opt/desk/backend/data/desk.sqlite` (owner `desk`), start the desk.

## Network and access

- **Hetzner Cloud Firewall** `desk-fw`: no public SSH. SSH goes over Tailscale (`hetzner-sa` resolves to the server's tailnet address; host key pinned to the public one).
- **Emergency SSH**: remove the server from `desk-fw` in the Hetzner console, or use the console's web terminal.
- **Password SSH** is off (`PasswordAuthentication no`); key only.
- **Gateway API ports** (4001, 4002) listen on localhost only and are not reachable over the tailnet.
- **Tailscale ACL**: members reach each other; the PC and the iPhone reach `tag:desk` on 22, 443 and 8443; members reach `tag:desk` on 443 (EP Desk).
- **Tailscale**: key expiry off for the server; VPN On Demand on the iPhone.

## Daily cycle

| Time (UTC) | What |
|---|---|
| 05:30 | Database backup |
| 06:00 | IBC restarts the logged-in Gateway (keeps the session without 2FA for about a week) |
| 06:00–06:02 | The desk reconnects on its own; each attempt bounded to 60 s, retried |
| Weekly | IB forces a full login: approve in IBKR Mobile (live only) |

## Logs and checks

```bash
ssh hetzner-sa
systemctl status desk ibgateway-paper ibgateway-live
journalctl -u desk -n 200 --no-pager            # desk log (reconnects, refusals, trims)
journalctl -u ibgateway-live -n 200 --no-pager  # IBC / Gateway log
curl -s http://127.0.0.1:8787/api/state | head -c 400
curl -s "http://127.0.0.1:8787/api/audit?limit=40"
curl -s "http://127.0.0.1:8787/api/chart-timing?recent=20"   # add &since=2026-12-28 for newer loads only
curl -s http://127.0.0.1:8787/api/page-perf   # results of ?perf=1 page checks
```

The Log tab in the page shows the same audit log live, with CSV export.

## Recovery

| Situation | What to do |
|---|---|
| Telegram: "Gateway has been down for 2+ min … keeps retrying" | The desk keeps retrying on its own (one alert per outage, a reminder every 3 h). Check `journalctl -u ibgateway-<mode>`. For live, a weekly 2FA may be waiting on the phone |
| Telegram: "… most likely logged out of IBKR" | The Gateway is running but stuck on a login dialog: another login with the same username took the session, or IB's reset. Retrying cannot fix it. Disconnect, then Connect on the desk (restarts the unit) and approve the login in IBKR Mobile. Avoid logging in to TWS or Client Portal with the Gateway's username while it runs |
| Telegram: "desk service is not answering" | `systemctl status desk`, `journalctl -u desk`; `systemctl restart desk` |
| Telegram: "Gateway … failed to start 3 times" | Login problem. Fix `live.ini`/`paper.ini`, then Connect again (the start limit resets after 10 min, or `systemctl reset-failed ibgateway-<mode>`) |
| "Gateway reconnect refused: not the live account" | The Gateway logged in to the wrong account; reconnecting stopped on purpose. Fix the login, then Connect |
| Orders refused "until the book syncs" | The Gateway is down or resyncing. Wait, or Disconnect and Connect |
| Desk restarted mid-session | It reconnects to the mode it was in and shows a reconnect report of anything that changed |

## Local development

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
npm run dev      # http://127.0.0.1:5173, talks to the desk on 8787
npm run build    # production bundle into frontend/dist
```

Other ports: start the backend with `DESK_ORIGINS=http://127.0.0.1:<page port>` and the page with `VITE_DESK=127.0.0.1:<desk port>`.

## Tools

| Tool | What |
|---|---|
| `tools/deploy_server.sh` | One-command deploy of `HEAD` (above) |
| `tools/pull_backup.ps1` | Pulls the newest server backup to the PC |
| `backend/tools/bench_orders.py` | Times the order path (p50 about 0.08 ms request to book change, file-backed store) |
| `backend/tools/smoke_paper.py` | Paper smoke test with client id 9: read-only checks; `--orders` places and cancels far-away 1-share orders, including a bracket. Refuses anything but a paper account |
