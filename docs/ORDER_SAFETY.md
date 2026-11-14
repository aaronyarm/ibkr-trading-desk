# Order safety

How the desk keeps an order from doing something you did not intend, from leaving a position without a stop, or from turning a long into a short. Every rule here is enforced **on the server**, so no button, hotkey, custom button, alert or second device can skip it.

The desk is **long only**. It never sends an order that opens a short on purpose; every rule below exists to stop one from happening by accident.

## The order path

```
key press / button / alert / custom button
  → WebSocket message (one id, never retried)
  → desk.submit()                 audit "request"
      ├─ duplicate message id? ─────────────── refuse
      ├─ Gateway connected and book synced? ── else refuse
      ├─ Close all without typed confirm? ──── refuse
      ├─ build the plan (hotkeys.py, pure)
      ├─ fit_sells: sells inside the position, stops shrink to what is left
      ├─ kill switch (daily loss)             buys only
      ├─ health: IB answering, quote live and fresh   buys only
      ├─ live guard: confirm + live cap        buys only, live only
      ├─ double press                          buys only
      └─ IbBroker.send()  (under the order lock)
           ├─ cancel the symbol's working orders, wait for IB to confirm (≤ 2 s)
           ├─ ask IB for the position count (≤ 1.5 s)
           ├─ re-check every sell against it
           └─ placeOrder (parent untransmitted, attached stop transmits both)
  → audit "sent" with timing → ack to the page
```

**One order at a time**: sends run under one lock. A second order (from the phone, a second tab or an alert) waits until the first one, including its cancel wait, is done. Two devices can never size off the same position at once.

**Never replayed**: if the socket or the Gateway drops, nothing is retried. The page shows the refusal and you decide.

## Rules for buys

| Check | Rule | Where |
|---|---|---|
| Size caps | Shares ≤ max shares; shares × price ≤ max order value | `hotkeys._buy_cap` |
| Position cap | A risk buy never builds a position over max position % of capital | `hotkeys.size_for_risk` |
| Stop below entry | The stop must be above zero, below the ask and below the last | `hotkeys._resting_stop`, `size_for_risk` |
| Prices present | No bid, ask, last or day range → refused, never guessed | `hotkeys._ask`, `_day_range`, `book.make_view` |
| Kill switch | Daily loss in R or losing-trade count hit → no buys until the next New York day | `desk._enforce_guard` |
| IB health | Three missed heartbeats, or the book not synced → no buys | `desk._enforce_health`, `health.assess` |
| Live data | Delayed (3) or frozen (2, 4) market data for that symbol → no buys, at any hour | `health.entry_check` |
| Fresh quote | 4:00–20:00 New York: no quote, or older than Max quote age → no buys | `health.entry_check` |
| Live confirm | On live, a buy must come from the red confirm card (or an alert's OK). An armed entry is confirmed when it is armed: the arm needs a second press and the server refuses a live arm without it | `desk._enforce_live`, `desk._arm_control` |
| Live cap | On live, shares and dollars must fit the live caps | `desk._enforce_live` |
| Double press | The same buy (symbol, size, type) within the double-press window → refused | `desk._enforce_repeat` |

## Armed opening-range entries

An armed entry is sent by the desk, not by a key press, so these rules are its own:

- **Same path, same checks**: it goes through `desk.submit` like any order: kill switch, IB health, a live and fresh quote for its symbol, live caps, double press, the order lock.
- **Confirmed in advance on live**, and only there: an entry armed on paper never goes out on live.
- **Never late**: read 2 s after the range ends, retried every 16 s (IB pacing) up to 3 times, dropped 2 minutes after the range. Not connected in that mode at the time = a miss.
- **Never twice**: the entry is marked `sending` in the database before the order goes out; one found in that state after a restart becomes `check` and is not sent again. A symbol with a buy stop-limit already working is skipped.
- **Stop fixed at send**: the share count is set then, so the stop does not follow a later low.
- **Only the desk's own plan**: the plan rides the order message as a Python object; a message from the socket is JSON and can never carry one.

## Rules for stops

- **Every entry carries a stop**, attached to it (parentId). The attached stop waits until the entry fills and IB cancels it with the entry.
- **Attached stops are GTC**, so a position is never left unprotected overnight.
- **Adding to a position you already hold**: the shares you hold get their own GTC stop, placed before the entry. The attached stop covers only the new shares. Reason: IB cancels an attached stop with its parent, so if the add never fills, an attached stop covering the whole position would take the old shares' protection with it.
- **Partial fill**: when an entry ends part-filled, its attached stop is cut by the shares that never came (`client._trim_children`). Example: hold 100, add 50, 20 fill. The add's own stop goes from 50 to 20; the stop for the 100 held is untouched.
- **Moving stops**: a stop key cancels and replaces after a confirmed cancel; a drag or trail modifies in place. The trail and a drag move every stop on the symbol at that price together, so the two stops an add leaves behave as one.
- **Stops trigger** (Settings) sets `outsideRth` on protective sell stops: regular hours only, or extended hours too.
- **No stop through the market**: a stop at or above the last is refused.
- **Watchdog**: a position held 30 s with no working stop sends a Telegram alert.

## Rules for sells

- **Inside the position**: a sell is never larger than the shares held (`book.fit_sells`). Working sell limits count against it. Resting stops are cut when a sell takes shares.
- **Cancel, confirm, then replace**: when a sell or a new stop replaces working orders, the desk cancels them and waits for IB to confirm each one is gone (`client._confirm_cancelled`, up to 2 s). It refuses the replacement if:
  - IB has not confirmed in time ("The old stop may already be gone: check the position is protected");
  - an old sell filled while it was being cancelled;
  - the position no longer covers the new sell.
- **Fresh count**: before every sell, IB is asked for the current position (`client._fresh_positions`, 1.5 s). If IB does not answer, the streamed count is used.
- **Exits are never held back** by the kill switch, the quote checks, the live guard or the confirm card.

## Prices

- **Tick-correct**: $0.01 at $1 and above, $0.0001 below.
- **Safe direction**: buy limits round **up** (never priced under the ask), stops and sell limits round **down** (a stop never lands above its level).
- **No float drift**: prices go through `Decimal` after dropping float noise; `12.34 − 0.01` is `12.33`, not `12.329999999999998`. Share counts are cleaned before the floor: `$10 ÷ (1.07 − 1.06)` is 1,000 shares, not 999.

## Connection and account

- **Localhost only**: the desk connects only to a Gateway on `127.0.0.1`. The Gateway API port is never public.
- **Port must match the mode**: paper ports 4002/7497 are refused for live, live ports 4001/7496 are refused for paper.
- **Account must match the mode**: paper accepts only `D…` accounts; live accepts exactly the account in `DESK_LIVE_ACCOUNT`. Checked on every connect and every reconnect. A wrong account stops reconnecting for good.
- **Orders off while down**: a Gateway drop sets the book not ready at once; every order is refused until IB has resynced positions, open orders, completed orders and executions.
- **Reconnect**: backoff from 2 s up to 15 s, same client id, each attempt bounded to 60 s. Survives the daily 06:00 UTC Gateway restart.
- **WebSocket origin check**: the socket refuses pages from any other origin, so a random website cannot place orders.

## Rejections

IB rejects an order through its error callback, not an exception. The desk:
- ties the error to the order and drops it from working orders;
- raises a **reject** event in plain words plus IB's text, for example `Price is not on a valid price tick (110: …)`;
- sends it to Telegram (Order rejections), the Log, a toast and a chime.

A confirmed cancel (202) and IB order warnings (399, 2109) stay quiet.

## Kill switches

- **Daily loss limit**: entries locked until tomorrow. Exits work.
- **Cancel all orders except stops**: every buy and sell limit on every symbol goes; protective sell stops stay.
- **Close all**: every order cancelled, every position sold at market. Requires the typed words `Close all`; the server refuses it otherwise.

## Known limits

| Limit | Effect | Workaround |
|---|---|---|
| Orders placed by DAS, TWS or IBKR Mobile are not visible | The desk only reads orders it placed (client id 1). A desk sell does not cancel a DAS stop: if both fill, you go short | Manage a DAS position only in DAS |
| Close all uses market orders | IB holds or rejects market orders outside regular hours | Use Flatten with limits, or close in TWS, outside 9:30–16:00 |
| Close all sells every position | On live this includes long-term holdings | Use Flatten per symbol |
| Low of day is IB's day low | Whether IB's low includes pre-market is not yet verified; the intended rule is regular-hours low only | Check against your charting platform between 9:30 and 9:45 |

## IBKR API audit (2026-10-16)

The desk was audited against a checklist of known IBKR API failure points (order ids, error handling, price math, cancel scope, market data, brackets, recovery, pacing, guards, speed, logging). The fixes that came out of it are in the changelog under 2026-10-16: bracket trim, add-to-position stops, GTC attached stops, data-type and quote-age checks in every session, loud rejections, directional tick rounding, double-press setting, key-press-to-fill timing, and the cancel-except-stops kill switch.

Still open by choice: visibility of orders from other platforms (DAS), Close all outside regular hours, and long-term holdings in Close all.
