# Live trading

How real-money trading is set up, switched on, used and switched off. Read [ORDER_SAFETY.md](ORDER_SAFETY.md) first: every rule there applies on live, plus the live guard below.

**Status (2026-10-16):** live is enabled on the server. The first real 1-share round trip (TSLA buy, GTC stop) went through.

## How live differs from paper

| | Paper | Live |
|---|---|---|
| Gateway unit | `ibgateway-paper.service` | `ibgateway-live.service` |
| IBC config | `/opt/ibc/paper.ini` | `/opt/ibc/live.ini` |
| Gateway settings dir | `/home/ibgw/Jts` | `/home/ibgw/Jts-live` |
| API port | 4002 | 4001 |
| Accounts accepted | Any paper account (`D…`) | Exactly `DESK_LIVE_ACCOUNT` |
| Login approval | None | IBKR Mobile (2FA) |
| Buys | Confirm card only if Settings › Confirm is on | **Always** the red confirm card |
| Size caps | Paper settings | Live's own settings (default 2,000 shares, $5,000 per order) |
| Risk settings | Paper's | Live's own (default capital = balance, risk 0.25%) |
| Screen | Normal | Red frame, `LIVE · U…` pill, tab title starts `LIVE` |
| Telegram | Normal | Every message starts `LIVE ·` |

## The live guard

Checked on the server for every order, from any source:

1. **Confirm**: a live buy must arrive with `confirmed: true`, which only the red confirm card (or an alert's "ask first" OK) sends. Anything else: *"Live entries need a confirm. Send it from the confirm card."*
2. **Live cap**: shares ≤ live max shares and shares × price ≤ live max order value. Otherwise: *"$X is over the live cap of $Y per order"*.
3. Sells, stops, moves, cancels and flatten never pass through it. Getting out is never slowed down.

Change the live caps in **Settings while connected to Live**: max order value and max shares. Live and paper keep separate values, so changing them on paper does not touch live. The value must be above 0; set a large number to effectively remove a cap. Keep it near your normal full position size: it is what stops an extra zero going out.

## Connecting

1. **Connect › Live**, type `LIVE`, press **Connect live**. The paper Gateway is logged out first.
2. Approve the login in **IBKR Mobile**. Telegram also prompts you.
3. The desk checks the account is exactly `DESK_LIVE_ACCOUNT`, syncs positions and orders, and shows the `LIVE` frame.

The live login uses the **main username**. IBKR allows one session per username: logging in to IBKR Mobile trading or TWS with the same username competes with the server. `ExistingSessionDetectedAction=primary` makes the server take the session back. Your stops are at IB either way.

**Weekly 2FA**: IBC restarts the Gateway daily at 06:00 UTC (2:00 New York), which keeps the login without 2FA for about a week. About once a week IB forces a full login, which needs one approval in IBKR Mobile.

## Server switch

Live is off until `/opt/desk/desk.env` names the unit and the one account:

```
DESK_LIVE_UNIT=ibgateway-live
DESK_LIVE_ACCOUNT=U…
```

Optional: `DESK_LIVE_HOST` (default `127.0.0.1`), `DESK_LIVE_PORT` (default 4001), `DESK_LIVE_CLIENT_ID` (default 1).

Credentials go only in `/opt/ibc/live.ini` (owner `ibgw`, mode 600), typed by the account holder. The desk never reads them.

### `live.ini` settings that matter

| Key | Value | Why |
|---|---|---|
| `TradingMode` | `live` | |
| `OverrideTwsApiPort` | `4001` | Live port |
| `ReadOnlyApi` | `no` | `yes` makes IB refuse every order (used for the first, read-only connect) |
| `ExistingSessionDetectedAction` | `primary` | The server takes the session back from another login |
| `ReloginAfterSecondFactorAuthenticationTimeout` | `yes` | Ask again if a 2FA approval is missed |
| `SecondFactorAuthenticationTimeout` | `180` | Seconds to approve on the phone |
| `AutoRestartTime` | `06:00 AM` | Daily restart (UTC), outside trading hours |
| `AcceptIncomingConnectionAction` | `reject` | Only trusted local clients |

## Rollout history

The rollout went through four gates, each checked before the next:

1. **Code with live off** (6f8b78f). Paper unchanged.
2. **Server switch**: live login in `live.ini`, account in `desk.env`.
3. **Read-only connect** (`ReadOnlyApi=yes`): account, balance, positions, quotes and stops checked against the IBKR app. All matched.
4. **Orders allowed** (`ReadOnlyApi=no`), then a 1-share round trip.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `437: Order can have only one flag Outside RTH or Allow PreOpen` | The username's TWS stock preset had **"Allow order to be routed and executed during pre-open session"** ticked. IB adds it to API orders, and it clashes with the desk's outside-RTH flag | In TWS (same username): Global Configuration › Presets › Stocks › Timing: untick the pre-open option, tick "Allow order to be activated, triggered or filled outside of regular trading hours". Apply, exit TWS, reconnect Live in the desk |
| "API client needs write access" in the Gateway log, order refused | `ReadOnlyApi=yes` | Set `ReadOnlyApi=no` in `live.ini`, reconnect |
| A market order pre-market sits as Submitted | IB holds market orders until the open | Use limit orders outside 9:30–16:00 |
| "That Gateway login is not the live account set up for this desk" | The Gateway logged in to a different account | Check `IbLoginId` in `live.ini` and `DESK_LIVE_ACCOUNT` |
| Paper side shows error 10197 | Paper and live logged in at once with the same username | Connect one mode at a time (the desk does this for you) |
| Connect live times out | 2FA not approved within 180 s | Connect again and approve on the phone |
| "IB Gateway (LIVE) failed to start 3 times" on Telegram | Wrong password or repeated 2FA timeouts | `journalctl -u ibgateway-live`; fix the login, then connect again |

## Before you trade live

- **Long-term holdings**: the live account holds positions you are not trading. **Close all sells them too.** They also have no stops, so the "position without a stop" alert fires for each one. Use Flatten per symbol.
- **DAS**: the desk cannot see orders placed by DAS. Do not exit a DAS-managed position from the desk.
- Pre-market: use limit orders.

## Switching live off

Remove `DESK_LIVE_UNIT` and `DESK_LIVE_ACCOUNT` from `/opt/desk/desk.env` and restart the desk (`systemctl restart desk`). The Live button shows *"Live trading is not set up on this server."* To block orders but keep the connection, set `ReadOnlyApi=yes` in `live.ini` and reconnect.
