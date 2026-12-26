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
      ├─ order names another symbol than the desk's? ─ refuse
      ├─ build the plan (hotkeys.py, pure)
      ├─ fit_sells: sells inside the position, stops shrink to what is left
      ├─ kill switch (daily loss)             buys only
      ├─ health: IB answering, quote live and fresh   buys only
      ├─ live guard: confirm + live cap        buys only, live only
      ├─ double press                          buys only
      └─ IbBroker.send()  (one action at a time per symbol)
           ├─ IB's share count and the known fills must agree (≤ 3 s), else nothing is sent and no stop is touched
           ├─ cancel the symbol's working orders, wait for IB to confirm (≤ 2 s)
           ├─ they must agree again (≤ 2 s)    (refused here: confirmed-cancelled stops are put back)
           └─ placeOrder (parent untransmitted, attached stop transmits both)
  → audit "sent" with timing → ack to the page
```

**One order at a time**: sends run under one lock, in the order the messages arrive. A second order (from the phone, a second tab or an alert) waits until the first one, including its cancel wait, is done. Two devices can never size off the same position at once. Flatten and Close all size nothing themselves and do not wait for that lock: each symbol has its own turn (`client._turns`), so one symbol never holds up the exit of another.

**Never replayed**: if the socket or the Gateway drops, nothing is retried. The page shows the refusal and you decide.

**The symbol you pressed on**: every order from the page carries the symbol on screen when it was pressed (the confirm card keeps it until you send). If the desk moved to another symbol in between, from the phone, a second tab or an alert action, the server refuses the order instead of trading the other stock. Custom buttons carry it too. Close all and Cancel all except stops act on every symbol and are never held back by one. A message without a symbol (an older open tab) is planned on the desk's symbol, as before. `desk._check_symbol`.

## One trusted share count

Every exit, buy and stop change uses the same count and the same check (`share_count.py`, `client._agree`). Per symbol the desk keeps two numbers:

- what **IB's position list** says;
- what the desk **expects**: the last count that matched, plus every fill since. Each order's filled total only ever rises, so a fill told twice, late, out of order or again after a reconnect counts once. This survives a lost link and a restart of the desk.

**They agree**: the desk may act. **They do not**: the desk asks IB again for up to 3 s (position list, order list, today's executions). When they still differ it sends nothing, leaves the stops alone and says IB's count, the expected count, whether each stop is still active, and "Sell in TWS or IBKR Mobile". Other symbols go on as usual.

| Situation | How the desk gets back to a trusted count |
|---|---|
| A fill or IB's count is late | It arrives, usually within a second |
| A trade in TWS, DAS or on the phone, and IB sends its execution | At once |
| The same without an execution, or a stock split | IB's new count held still for 30 s (`STEADY_SECONDS`). You are told to check the size of your stop |
| A known fill that IB's count never shows | IB's count held still for 5 min (`STEADY_AFTER_FILL_SECONDS`) |
| A holding or a working order that IB's list leaves out, without ever saying 0 or cancelled | Never by waiting. IB lists it again, its completed orders say it ended, or you confirm it |

- **A late fill after a count was taken over** may be in that count already. It is never simply added. Its execution time decides: made later than the count, it counts; made before, or no time known, the symbol is uncertain again (`ShareCount.fill`).
- **Confirming IB's count by hand** (`desk._accept_count`) is offered only in the last case of the table. It takes two presses, shows both counts and any missing order by number, asks you to look at IB first, and the server refuses it when a number changed meanwhile. It sends nothing and cancels nothing. "Got it" is a different button and never does this.
- **A stop that still works while no shares show** is never taken by the desk: a buy is refused and Close all leaves the stop and says so, because IB's list can leave a holding out for a moment. If you hold none, cancel that stop yourself.
- **Too late to cancel**: IB can answer a cancel with an error just before it reports the fill. The symbol stays uncertain until the fill shows, or IB's executions show none for 10 s (`TOO_LATE_SECONDS`). So that Flatten is refused, with an urgent alert when the stop is gone, and works 10 s later. If IB knows no such order, its executions decide at once. If IB said "Filled", only the fill or your confirmation ends it.
- **Shares that may have no stop** (`client._bare`): when an exit already cancelled the stop and then cannot sell, and not every share could get its stop back (the smaller count is 0 or lower than the larger one, IB rejects or does not confirm the restored stop, the link drops), an **URGENT** alert goes to the page and Telegram at once. It has no category, so it cannot be switched off. It stays, also after "Got it" and a restart, until IB's own lists show a working stop for every share, wherever it was placed, or no shares.

**What still waits by the clock**, and why: the 30 s and 5 min above, because IB never says why a count changed; 10 s after "too late to cancel"; the stop check's 30 s, because it cuts a stop without anyone pressing a key.

## Rules for buys

| Check | Rule | Where |
|---|---|---|
| Size caps | Shares ≤ max shares; shares × price ≤ max order value | `hotkeys._buy_cap` |
| Position cap | A risk buy never builds a position over max position % of capital | `hotkeys.size_for_risk` |
| Stop below entry | The stop must be above zero, below the ask and below the last | `hotkeys._resting_stop`, `size_for_risk` |
| Prices present | No bid, ask, last or day range → refused, never guessed | `hotkeys._ask`, `_day_range`, `book.make_view` |
| Kill switch | Daily loss in R or losing-trade count hit → no buys until the next New York day. On paper and live the lock **latches**: a day that bounces back does not reopen entries, and raising the limit does not either. It is kept per mode in the store, so a restart keeps it and a paper lock never locks live. The day's P&L leaves out **core** holdings, so their moves neither trip the switch nor hide a trading loss. On paper and live the loss limit trips only on IB's own day P&L received today: P&L since cost (a swing trade down since entry) or yesterday's figure never latches a lock | `desk.guard`, `desk._enforce_guard` |
| IB health | Three missed heartbeats, or the book not synced → no buys | `desk._link_problem`, `health.assess` |
| Live data | Delayed (3) or frozen (2, 4) market data for that symbol → no buys, at any hour | `health.entry_check` |
| Fresh quote | 4:00–20:00 New York: no quote for **the symbol bought**, or older than Max quote age → no buys. In the regular session the limit is never looser than the watchdog's 15 s. The chart symbol's quote does not matter: a stale chart never blocks an armed entry or alert buy on another symbol | `desk._enforce_health`, `health.entry_check` |
| Live confirm | On live, a buy must come from the red confirm card (or an alert's OK). An armed entry is confirmed when it is armed: the arm needs a second press and the server refuses a live arm without it | `desk._enforce_live`, `desk._arm_control` |
| Live cap | On live, shares and dollars must fit the live caps. A market buy is priced off its own symbol's ask | `desk._enforce_live` |
| Double press | The same buy (symbol, size, type) within the double-press window → refused | `desk._enforce_repeat` |
| Moved buys | Dragging a working buy limit **up**, or moving a buy stop either way, passes the kill switch, size caps, IB health, quote checks, live confirm and live cap like a new buy. Dragging a buy limit down is always free. The attached stop does not move with the entry, so the live confirm card shows the new risk | `desk._enforce_move` |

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
- **Partial fill**: when an entry ends part-filled, its attached stop is cut by the shares that never came (`client._cut_after_buy`), once the share count agrees. Example: hold 100, add 50, 20 fill. The add's own stop goes from 50 to 20; the stop for the 100 held is untouched. It is never cut below what the buy bought, and if IB does not take the cut the trader is told and the stop check runs again.
- **A stop larger than the position** (`stop_check.py`, `desk._run_stop_check`): the trim above needs the desk to see the entry end. If the desk or the link was down then, the stop kept its full size and could sell into a short. The check skips a symbol whose share count is uncertain; that has its own notice. So after every connect, reconnect and restored link the desk asks IB for all positions and all open orders, other apps' included, and compares stops with shares held. The trader is always told, on the page and on Telegram. The desk cuts a stop only when all of these hold: IB answered both lists in full; the shares and orders of the symbol have not changed for 30 s, because IB's share count can trail a fill; nothing was sent for the symbol since the look; no other order on the symbol is open; every stop is the desk's own, resting, not part-filled and not linked to another order; one stop can take the whole cut. It changes that stop in place, once, and says it worked only when IB lists the new size. It never enlarges a stop, never cancels one, and never acts when no shares are left: it says so and leaves the cancel to the trader. While something is still wrong it looks again every 30 s. When all is well it still looks again 30 s and 180 s after the reconnect, because a Gateway that just logged in can list orders late. It reads without the order lock and takes the lock only to send the cut, so no order waits behind it.
- **One question at a time** (`client._list`): `ib_async` keeps one answer per list, so a second request while the first is unanswered takes the tail of the first answer for the whole list, and holdings seem gone. The stop check and the count before a sell share one request. A list IB never sends is given up after 10 s, and the next answer is not trusted. A holding that a list leaves out stays on the book as missing (see above).
- **An error on a resting order** (`client._keep_live`): `ib_async` calls the order cancelled, also when IB only refused a change and the old order still works. The desk keeps it on the book and asks IB. Missing from two full lists in a row, it is removed and the trader is told. After the desk has asked for a cancel, only IB's own word that the order is cancelled counts, never a refusal of an earlier change.
- **Moving stops**: always in place, with the same order number (`client._move_long_stop`). A stop key, and a buy that moves the stop of the shares already held, work in this order: move the price of every stop, wait for IB's yes, cancel the symbol's other orders, wait for that, count again, and only then change a size. Both counts must be trusted ones. A buy goes out last. So whatever IB answers, or wherever the link or the desk stops, the old or the new stop is there, and stops and other sells never add up to more than the shares held.
  - **Refused or no answer**: the old stop stays, on the book too. The page and Telegram say which stop did not move. Nothing after it is sent.
  - **An order that fills while it is being cancelled**: the sizes wait until IB's count shows the fill. If it does not in time, they are left alone and the trader is told.
  - **Orders placed outside the desk** are counted, so the desk's stops cover only the shares those do not sell. They are never changed.
  - **A stop that fills while it is moved**: the desk stops there and tells the trader. It never places another one.
  - **No full list from IB**: nothing is sent, because a stop placed elsewhere may be there. The old stop stays as it is.
  - **After silence or a lost link** the desk asks IB for its order list until it knows where the stop is, and tells the trader (`client._real_stop`, `client._tell_lost`).
  - **Flatten and Close all go first** (`client.exit_first`): they end the wait of a stop key, and of any waiting in the queue. A buy that waited for its stop is not sent. This holds from the moment the message arrives, also in the same browser tab. The exit then counts, cancels, waits for IB's word, counts again and sells that number, so a second press cannot sell the same shares again. It needs no quote and no trading capital, and is sent even when its page closes while it waits. Other waiting orders of a closed page are dropped and told on Telegram (`desk.page_gone`).
  - **A buy with no shares held** cancels the symbol's old orders first (`client._clear_and_buy`). If an old buy filled after all, its stop stays and the new buy is not sent.
  - **Time**: at most about 3.5 s when IB does not answer.
  - **A new stop outside these keys** (opening-range buy, trail, manual stop) covers only the shares that no other working sell covers, outside orders included (`client._leave_room`).
  - A drag and a trail do not hold up other orders. If IB refuses, the page and Telegram say so a moment later.
- **A refused replace puts the old stop back**: when a sell has cancelled the symbol's orders and is then refused (IB did not confirm every cancel in time, an old sell filled meanwhile, or the long no longer covers the new sell), the desk re-places each old stop IB confirmed **Cancelled**, at its old price and time in force. Together with every sell still working or still on its way out, the restored stops never cover more than the smaller of IB's count and the expected one, so they can never sell into a short. A stop whose cancel IB has not confirmed is not put back, since it may still be live. A stop the price has already fallen through (at or above the last) is not put back, because it would sell at once; the refusal says so and that the position is unprotected. The refusal says what came back (`client._put_back`). The trail and a drag move every stop on the symbol at that price together, so the two stops an add leaves behave as one.
- **Stops trigger** (Settings) sets `outsideRth` on protective sell stops: regular hours only, or extended hours too.
- **No stop through the market**: a stop at or above the last is refused.
- **Watchdog**: a position with any shares no working stop covers for 30 s sends a Telegram alert, with the count when stops cover only part of it (`book.uncovered`). Shares behind a working sell limit count as uncovered, since the limit does not protect them. If more shares go bare later, it alerts again. A **short** is alerted at once, with no grace: the desk is long only, so a short is always an accident.
- **Trails belong to their mode**: a trailing stop set on demo, paper or live runs only in that mode, so a paper trail never places or moves a stop on a live holding. (Trails saved before this became one per mode, unchanged, when the desk first started with it.)

## Rules for sells

- **A partial sell keeps the rest protected**: Sell 33% and Sell 50% near the last place a GTC stop on the shares left, one cent under the low of day, or at the old stop if that was higher. A sell is never held back by its stop: if no level can be placed, the sell goes alone and the watchdog alerts (`hotkeys._stop_after_sell`).
- **Inside the position**: a sell is never larger than the shares held (`book.fit_sells`). Working sell limits count against it. Resting stops are cut when a sell takes shares.
- **Cancel, confirm, then replace**: when a sell replaces working orders, the desk cancels them and waits for IB to confirm each one is gone (`client._confirm_cancelled`, up to 2 s). It refuses the replacement if:
  - IB has not confirmed in time ("The old stop may already be gone: check the position is protected");
  - an old sell filled while it was being cancelled;
  - the position no longer covers the new sell.
- **Trusted count**: before every sell, IB is asked for its position list, and its count must match the known fills (see above). When the list does not come in time, the streamed count will do only if it matches.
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

- **Daily loss limit**: entries locked until tomorrow (latched, per mode; core holdings left out). Exits work.
- **Working buys are cancelled when entries lock** (`desk._pull_buys`), core symbols included. Sell stops and sell limits stay, and so does a buy on a symbol held short, since it closes the short. The desk checks on every book push and every 5 s, so a buy that was on its way out when the switch tripped goes too. It asks IB up to 3 times, 10 s apart, then sends a Telegram alert to cancel by hand. A buy can still fill before IB takes the cancel. While the Gateway is down nothing can be cancelled; it runs once the book syncs.

## Alert actions

- An alert's action (buy, custom button, cancel entries) runs only in the mode the alert was set in. In another mode the alert still tells you, and says the action was not run. An alert that trades can only be set while connected to paper or live (or in demo). Alerts set before alerts kept their mode run their action in any mode, as before; set them again to tie them to a mode.
- **Cancel all orders except stops**: every buy and sell limit on every symbol goes; protective sell stops stay.
- **Close all**: every order cancelled, every position sold at market. Requires the typed words `Close all`; the server refuses it otherwise.

## Known limits

| Limit | Effect | Workaround |
|---|---|---|
| Orders placed by DAS, TWS or IBKR Mobile are counted, never changed, and only those IB reports to the API | The desk only acts on orders it placed (client id 1). A desk sell does not cancel a DAS stop: if both fill, you go short | Manage a DAS position only in DAS |
| You trade a symbol in TWS and IB sends no execution for it, and then an order of the desk fills for **the same number of shares** before the desk took the new count over (30 s) | IB's count already shows the first trade, and the desk takes it for the second one. Until IB's count shows the desk's fill too, both numbers look right and an exit could sell shares that are gone. Every exit asks IB for a new list first, so this needs a list that itself trails the fill. Half sold in TWS and half by a desk limit or stop is such a case | After a trade in TWS, wait until the share count line is gone before you use the desk for that symbol |
| Whether IB sends this desk the executions of other apps, and a 0 for a holding that was sold, is not documented | If not, a trade made elsewhere blocks orders for that symbol for 30 s, and a holding sold elsewhere may need your confirmation | Check on Paper |
| Close all uses market orders | IB holds or rejects market orders outside regular hours | Use Flatten with limits, or close in TWS, outside 9:30–16:00 |
| Close all sells every position | On live this includes long-term holdings | Use Flatten per symbol |
| Low of day is IB's day low | Whether IB's low includes pre-market is not yet verified; the intended rule is regular-hours low only | Check against your charting platform between 9:30 and 9:45 |

## IBKR API audit (2026-10-16)

The desk was audited against a checklist of known IBKR API failure points (order ids, error handling, price math, cancel scope, market data, brackets, recovery, pacing, guards, speed, logging). The fixes that came out of it are in the changelog under 2026-10-16: bracket trim, add-to-position stops, GTC attached stops, data-type and quote-age checks in every session, loud rejections, directional tick rounding, double-press setting, key-press-to-fill timing, and the cancel-except-stops kill switch.

Still open by choice: visibility of orders from other platforms (DAS), Close all outside regular hours, and long-term holdings in Close all.
