# Changelog

All notable changes to the desk, newest first. Dates are UTC. Each entry links its commit. Test counts are the backend suite after the change.

Sections: **Added** (new features), **Changed** (behaviour changes), **Fixed** (bugs), **Safety** (order-safety rules), **Ops** (server and deploy).

---

## 2026-12-25 — Stale chart loads are cancelled

### Changed

- **A chart load you have moved past is cancelled**, at IB too. Before, switching symbols or timeframes while a chart was still loading left the old request running until IB answered, then threw it away. Fast clicking through a list queued those requests behind IB's history pacing and slowed the chart you actually wanted. Now a newer load for the same pane cancels the older one: the IB request (`cancelHistoricalData`), its live-update stream, and the task. IB refuses a cancel in the first moments of a request, so a refused one is repeated until IB confirms it. Other panes are not touched. `/api/chart-timing` counts these as `cancelledLoads`.

383 tests.

---

## 2026-12-27 — One trusted share count

### Safety

- **The desk sells, buys or moves a stop only when IBKR's share count matches the fills it knows.** Before, several timers and special cases each guessed what a late count meant, and in rare orders of events an exit could sell more than you held or leave bought shares without a stop. One shared count replaces them all.
- **When the two do not match, nothing is sent and your stops stay.** Within a few seconds you see IBKR's count, the count the desk expected, whether each stop is still active, and "Sell in TWS or IBKR Mobile". Other symbols are not held up.
- **Trades made elsewhere and stock splits clear by themselves**: at once when IBKR reports the execution, else after its count held still for 30 seconds. A fill that arrives after that is never counted twice.
- **A holding or an order that is missing from IBKR's list is not taken for sold or cancelled.** Buys and Close all leave its stop alone. If it is really gone you can confirm that, in two steps that show both counts. "Got it" never does this.
- **Shares that may have no stop bring an urgent alert at once**, on the page and on Telegram, when a Flatten cancelled the stop, could not sell and could not put every stop back. It stays until IBKR shows a stop again.
- **A stop that still works while IBKR shows no shares** is never cancelled by a buy key or Close all any more. Cancel it yourself if you hold none.

### Changed

- A stop key sends nothing when IBKR does not answer with its full lists. Before, it still moved the price.
- An exit that IBKR's count does not support is refused. Before, it sold the smaller number.

1,147 tests.

---

## 2026-12-25 — Stops move in place

### Safety

- **A stop key changes the stop that is there instead of cancelling it and placing a new one.** The shares were without a stop from the cancel until the new one was in. Now the order keeps its number and the old stop works until IB takes the new price. The same goes for a buy that moves the stop of the shares you already hold.
- **If IB refuses, the old stop stays and you are told**, on the page and on Telegram. A buy after it is not sent. This also covers dragged and trailing stops.
- **Several stops on one symbol all move**, and together cover exactly the shares held. A stop placed outside the desk is counted but never changed, so a stop key, an opening-range buy, a trail or a manual stop no longer adds a second stop on the same shares. Partial sells still can.
- **Flatten and Close all go ahead of a stop key.** They ended up behind it for up to 3.5 seconds when IBKR did not answer. Now they end its wait, also from the same browser tab, where the desk used to take one message at a time. A buy that waited for its stop is not sent.
- **A second Flatten or Close all cannot sell the same shares again** while IBKR's share count is a moment late, and one pressed just after a stop filled cannot either. An exit sells what you hold when it is sent, including shares a buy brought in at the last moment.
- **The desk asks IBKR where the stop really is** when IBKR gave no answer or the link dropped, and tells you on the page and on Telegram.
- **Sizes are worked out from a fresh count.** When an order fills or the position changes while a stop moves, the desk counts again before it changes a size. When the stop itself starts to fill, the desk stops there and tells you.

- **Pressing a buy key again never takes the stop of a buy that filled after all.** With no shares held, the desk cancelled the old buy and its stop and sent the new buy. If the old buy filled at that moment, its shares had no stop and the desk said "Sent". Now that stop stays, the new buy is not sent, and you are told.
- **An exit waits up to a second for shares a buy just brought**, and says so when IBKR's count still misses them. It also waits for the fill behind a "too late to cancel", and a short loss of the link no longer makes it forget a fill. Both could sell more than you held.
- **Flatten, Close all and stop keys work without free cash.** With "trading capital follows cash" on and no cash left, the desk refused them. Flatten and Close all no longer need a quote either.
- **Flatten and Close all are sent even when the page closes** while they wait. Other waiting orders are dropped, and Telegram says so.

591 tests.

---

## 2026-12-25 — Stops larger than the position

### Safety

- **After every reconnect the desk checks that no stop sells more shares than you hold.** A buy that ended part-filled while the desk was off left its stop at the full size, with no fix and no warning; triggered, it would have sold you short. The desk now asks IB for every position and open order, always tells you on the page and on Telegram, and cuts the stop to fit when the data is complete, has not changed for 30 seconds, and nothing else on the symbol is open. It never enlarges or cancels a stop. Orders never wait behind the check.
- **A stop IB complains about stays on the desk.** When IB refused a change to a stop, the desk took the stop for cancelled, although the old one still worked. A trailing stop could then put a second one next to it. The desk now keeps it and asks IB whether it still exists.
- **A part-filled buy is taken off its stop once.** Hearing twice that the buy ended could cut the stop twice. If IBKR does not take the cut, you are told and the check runs again.
- **A refused change is no longer taken for a confirmed cancel.** Drag a stop, press Flatten, and IBKR refuses the drag: the desk took the stop for gone and sold, while the stop still worked. It now waits for the cancel itself.
- **A position list that misses a holding is asked for again** before a sell or a check believes it.
- **The Telegram switch "Position without a stop" is now "Stop missing or too large"** and covers both. Your on/off choice is kept.

462 tests.

---

## 2026-12-25 — Entry plans for the trade journal

### Added

- **Every buy sent on paper or live records its plan**: action, shares, planned entry, stop, dollar risk, 1R and shares already held. IB's reports carry only the fills. `GET /api/plans` returns each plan with its fills and IB's execution ids, for the trade journal to read.

377 tests.

---

## 2026-12-25 — Chart timings survive a restart

### Changed

- **Chart load times are stored in the desk database** (newest 5,000) and read back at start. A deploy used to wipe them, so a sample needed one unbroken session. Now they add up during normal use. `GET /api/chart-timing?since=2026-12-28` counts only newer loads, to compare before and after a change.

373 tests.

---

## 2026-12-25 — Deploys leave the running packages alone

### Ops

- **One Python environment per `requirements.txt`.** A deploy with new requirements installed them into the running desk's environment before the tests, so a failed deploy left new packages behind and a rollback kept them. Each set now gets its own environment in `/opt/desk/venvs`, `backend/.venv` links to the one in use, and the rollback copy carries the link.
- **The deploy itself is tested** on every push (`tools/test_deploy.sh`): new packages, a failing suite, a failed install and a rollback, on a scratch tree.

---

## 2026-12-25 — Order-safety gaps

### Safety

- **A stop that covers only part of a position no longer counts as full protection.** Holding 100 shares with a stop for 20 showed as protected and sent no alert. The watchdog now alerts on the uncovered shares, the Positions table, the Trade panel and the position check show them, and breakeven needs every share stopped at or over cost. Risk and open risk add up each stop for its own shares.
- **The kill switch cancels working buys.** It refused new buys but left resting ones working, so they could still fill. Sell orders stay.
- **Moving a buy passes the entry checks.** Dragging a buy limit up, or moving a buy stop, skipped the kill switch, size caps, quote checks, live confirm and live cap. On live it now shows the confirm card. Dragging a buy limit down is always free.

### Fixed

- **The no-stop alert works again after a reconnect.** A position that got its stop while the Gateway was down was remembered as already reported, so losing that stop later sent nothing.
- **The confirm card shows wherever a buy can be dragged.** The phone switches to the Trade tab for it, and pop-out charts show it over the chart.

370 tests.

---

## 2026-12-24 — Open risk column

### Added

- **Open risk on positions.** The Positions table shows the money each trade still loses against its average cost if the stop fills: 10 shares at $100 with the stop raised from $90 to $97 goes from $100 to $30. Once the stop is over cost it shows the locked-in profit with a `+` in green. The total adds only trades still at risk. The Risk column is unchanged: it measures from the last price, so it includes open profit.

### Changed

- **Book tables scroll sideways on desktop.** When the Positions, Orders or Fills columns do not fit the panel, the table scrolls horizontally instead of cutting off the right-hand columns. The symbol column stays pinned on the left, as on phone.

---

## 2026-12-16 — Page perf check

### Added

- **`?perf=1` page check.** Open the desk with `?perf=1` and it measures itself for 30 s after a 5 s settle. It records how busy the page keeps the main thread (a MessageChannel ping loop) and how smooth its frames are (requestAnimationFrame), so it works on an iPhone with no console. The result shows in a box at the bottom left (tap to close) and goes to the desk: `GET /api/page-perf` lists this session's runs, newest first, and each one is logged. A run is thrown away if the page was hidden, or if frames stopped (window covered). Without the flag nothing changes.

---

## 2026-12-16 — Chart load timing

### Added

- **Click-to-drawn chart timing.** A symbol or timeframe change starts a clock on each pane it reloads; the page reports back once the new bars are on screen. The desk splits its own part: queue (message to load start), server (load start to bars landed, with the contract lookup and IB's history answer inside it) and push (landed to the snapshot on the socket). The rest is the socket and drawing. `GET /api/chart-timing` shows p50/p95/max for cached and fresh loads against the targets (500 ms cached, 1.5 s fresh, at p95), with intraday and daily charts kept apart, the p50 of each part, and the latest switches. A switch over its target is logged as a `slow chart` warning. Demo charts are not measured. The records live in memory, so a restart clears them. This is step one of the chart-speed work: the numbers decide what to fix next.

---

## 2026-12-16 — Bar close countdown

### Added

- **Countdown to the bar close** under the live price on the price axis, the way TradingView shows it: `mm:ss`, `hh:mm:ss`, or `Nd hh:mm` for weekly and monthly bars. Intraday bars count to the end of the bar, capped at the session close (16:00, or 20:00 with extended hours). Daily, weekly and monthly bars count to 16:00 today, Friday, or the last weekday of the month. It hides when the market is closed or the newest bar is not the one forming now. Holidays and 1 pm early closes are not known to it yet, so on those days it counts to 16:00.

---

## 2026-12-04 — Charts open on the recent bars

### Changed
- **A chart opens on its newest bars**, not the whole range: about one bar per 12 px of chart width, never fewer than 50 or more than 120. This applies on load, on a symbol or timeframe change, and when the layout changes. Older bars are still loaded, so scroll or zoom out to see them. The Reset view button and Insert still show every bar in range.

### Fixed
- **Demo charts no longer mix symbols.** In the demo book a chart pinned to another symbol (SPY, QQQ) took the desk symbol's price on its last bar, and its bars then replaced the desk symbol's own history. Each demo chart now follows only its own symbol. Paper and live were never affected.

336 tests.

## 2026-12-02 — Partial sells keep the rest stopped

### Safety
- **Sell 33% and Sell 50% near the last now stop the shares left** one cent under the low of day (GTC), instead of leaving them with no stop after cancelling the old one. A working stop that was higher is kept, so a partial sell never lowers protection. If no level can be placed (no day range yet, or the price is through it), the sell still goes out alone and the unprotected alert speaks up.

335 tests.

## 2026-12-02 — Review fixes

### Safety
- **Kill switch latches.** Once the daily loss or losing-trade limit trips on paper or live, entries stay locked for the rest of the New York day even if P&L recovers. Changing the limit does not unlock it either. The loss limit trips only on IB's own day P&L received today, never on P&L since cost or yesterday's figure. The lock is stored per mode with its reason, so a restart keeps it and a paper lock never locks live. Demo still follows the numbers.
- **Core holdings are left out of the kill switch.** The day's R is the account's day P&L minus the core holdings' day P&L (IB's per-position figure, else an estimate from yesterday's close), so a long-term holding's move neither trips the switch nor hides a trading loss.
- **Orders carry the symbol they were pressed on.** The page sends the symbol on screen with every order, ticket, trim-at-click and custom button. If the desk moved to another symbol before the order is handled (phone, second tab, alert action), the server refuses it instead of trading the other stock. Close all and Cancel all except stops are never held back by it; messages without a symbol are planned as before.
- **Trails belong to their mode.** The `trails` table gains an `account` column (primary key account + symbol). A trail set on demo, paper or live runs only there, so a paper trail can never place or raise a stop on a live holding. Each trail saved before this is copied to every mode on first start, so nothing changes until you change it.
- **Alert actions belong to their mode.** New alerts keep the mode they were set in; their action (buy, button, cancel entries) runs only there, and elsewhere the alert only tells you. Older alerts keep running their action in any mode until set again. An alert that trades can't be set while disconnected.
- **Entry quote checks use the symbol bought.** A stale chart symbol no longer blocks an armed entry or alert buy on another symbol. In the session the per-symbol limit is never looser than the watchdog's 15 s.
- **A refused replace puts the old stop back.** When an order cancelled the symbol's working orders and was then refused, each old stop IB confirmed Cancelled is re-placed at its old price, capped so stops plus every sell still working never exceed the long IB reports. Unconfirmed cancels, and stops the price has fallen through, are not put back; the refusal says so.
- **A short is alerted at once** on Telegram and in the Log (`short`), without the 30 s unprotected grace.
- **Live cap prices a market buy off its own symbol**, not the chart symbol.

### Fixed
- Settings refusals name the real range ("Risk % has to be above 0 and at most 10"), not "has to be above zero".

### Changed
- `state()` and the book push share one builder (`_add_desk_state`), so a new field is added once.

### Ops
- **Deploy tests before it touches anything.** `tools/deploy_server.sh` unpacks into `/opt/desk/.stage` and runs the suite there as `desk`; only a pass swaps code and page in. It keeps `/opt/desk/.rollback/previous.tgz`, replaces `backend/app`, `tests`, `tools` whole, and refuses during market hours or with an armed entry in flight unless `DESK_DEPLOY_FORCE=1`.
- **CI**: GitHub Actions runs the backend suite and the page build on every push (`tests.yml`), plus the shared security workflow (`security.yml`: gitleaks, semgrep, trivy). Local gitleaks pre-commit hook.

330 tests.

## 2026-11-14 — Armed opening-range entries

### Added
- **Arm an ORH entry before the range exists.** Entry › Breakout over the 1-min or 5-min opening range now shows **Arm** until the range is set. When the first 1 or 5 minutes of the regular session are over, the desk reads the range from that session's 1-minute bars and sends the usual buy stop-limit one cent over the range high by itself, for the entry's own symbol, without moving the desk off the symbol on screen. Arm any time before the range ends, or after the close for the next session; several symbols can be armed at once (10 a day). `app/armed.py`, table `armed_entries`.
- **Stop read from the range.** It follows the saved ORH stop: "low of day" is the range low, "half range" the middle of the range, each one cent under; 3-day low and % under the trigger work as before. The level is fixed when the order goes out. It does not depend on IB's day-low tick.
- **Three rules, all in Settings › Armed opening-range entries:** a range wider than *Widest stop* (5% under the trigger) is skipped and you are told; a working entry is cancelled when the range low breaks before the high (checked once a second on the last price); an entry still unfilled at *Cancel if unfilled at* (10:30 New York) is cancelled.
- **Armed entries list** in the Entry panel: every armed entry on any symbol with its status (armed, working, filled, cancelled, skipped, refused, missed, failed), the trigger, limit and stop once sent, and a cancel that also pulls a working order. Telegram (Price alerts) and the Log say when one is sent, skipped, refused, missed or cancelled.

### Safety
- **On live, arming is the confirm.** The order goes out with no confirm card, so the arm itself needs a second press on the page and the server refuses a live arm without it. An entry armed on paper never goes out on live.
- **Every order check still runs when it is sent**: kill switch, IB health and a fresh live quote for that symbol, live size caps, double press, the order lock. A refusal is reported, never retried.
- **Never late, never twice.** The range is read 2 seconds after it ends, retried at IB's pacing (16 s) up to 3 times, and given up 2 minutes after the range: a breakout that may already have happened is not chased. If the desk was not connected in that mode when the range was set, the entry is a miss. An entry caught mid-send by a restart is marked "check" and not sent again; a symbol that already has a buy stop-limit working is skipped.
- **New positions only.** A symbol you already hold cannot be armed, and an armed entry is skipped if you bought the symbol meanwhile: an add also puts a stop on the shares held, and that stays a key press with its preview.
- The desk can plan an order for a symbol other than the one on screen (`make_view(book, symbol)`); only a plan the desk built itself can ride an order message, never one from the socket.

312 tests.

## 2026-10-28 — ADR in dollars

### Added
- **ADR in $** next to ADR % in the symbol bar: the same 20 sessions' average high minus low.

285 tests.

## 2026-10-28 — Order preview % is of trading capital

### Changed
- **Order preview size %** (Position value in the Trade panel, "Of capital" on the hover preview) is now the buy's share of trading capital, the same base the max position % caps against. A 50% max position reads 50%. It was the share of net liq (all holdings plus cash), which read 13% for the same buy. The net-liq % is on hover. Sell previews still show the share of the position.

285 tests.

## 2026-10-28 — Position size, realized and unrealized columns

### Added
- **Size** column in Positions, between Acct and Stop: the position's value, shares × last (100 shares at $1 is $100). A non-USD holding shows its own currency, like its P&L. The column sorts by dollar value.
- **Realized** and **Unrealized** columns in Positions, between R and Acct, so the top bar's totals break down by symbol. Realized is today's realized P&L on the symbol (partial sells, net of commission); Unrealized is the open P&L on the shares still held. In live both come from IB's per-position P&L stream; without it the desk sums today's closing fills and uses last minus average cost. A symbol sold out completely leaves the table, so its realized P&L shows only in the top bar and Fills.

285 tests.

## 2026-10-27 — Watchlist prices no longer crowded out

### Fixed
- **Main and Markets showed `—` with no prices.** The desk streams quotes for a capped number of symbols, filled list by list. The EP gappers list had grown to 62 names and came first, so it used up all 40 streams and Main and Markets got none. Lists now fill in a fixed order (active symbol, positions, alerts, Markets, Main, other lists, then EP gappers newest first), and the cap is 80 (IB allows 100 lines; depth and the tape use one each).

284 tests.

## 2026-10-27 — 3 minute chart preset

### Added
- **3m** button in the chart timeframe menu (3 minute bars, 5 days). The presets now sit in three even rows. 3 minute bars were already in the Bars list and on F1 (today only).

## 2026-10-27 — Realized P&L in the top bar

### Added
- **Realized** metric in the desktop top bar, after Unrealized: today's realized P&L from IB (the phone Book tab already had it). Hidden on narrow windows with Unrealized.

## 2026-10-27 — Charts load fast and never hang

### Fixed
- **Charts sometimes never loaded.** ib_async waited up to 60 s for IB's history reply, then returned no bars and no error, so the chart sat on "Loading" for good. Chart requests now time out after 15 s, are asked a second time, then show "Chart did not load: ..." and are asked again every 30 s until IB answers.
- **Switching symbols waited for every chart in turn.** The daily and intraday charts loaded one after the other, and the switch held up the page's socket until all of them arrived, so orders and previews sent meanwhile waited too. Charts now load in parallel in the background; the symbol, quotes and buttons switch at once and each chart appears when IB sends it.
- Changing a chart's timeframe no longer draws the old bars under the new timeframe while loading.

### Changed
- **Recent charts are cached for 10 minutes.** Going back to a symbol you just viewed shows its chart at once, then updates.
- The desk log records chart loads slower than 3 s (`history SYMBOL size span: N bars in X s`).

283 tests.

## 2026-10-25 — Faster, smoother page

### Changed
- **Charts stop redoing history work on every tick.** Bar dates, news buckets, the legend lookup, label widths and RS leads are recomputed only when a bar is added; a tick touches only the forming bar.
- **Formatters built once** (`money`, the session clock, bar dates), and intraday VWAP no longer builds a date string per bar per tick.
- **No forced layout per update**: the Settings dialog's viewport readout ran on every desk update even with the dialog closed.
- **Hidden phone tabs pause** (`Frozen`): charts, Book, Trade and Lists skip rendering while off screen and catch up when shown.
- Session clock memoised.
- `DESK_DEMO_TICK` env var speeds the demo book up for page benchmarks.

Measured at 10 updates/s: desktop script time −33%; slow-CPU desktop dropped frames 112 → 43; phone at slow CPU −54% script time and dropped frames 35 → 0. Details in docs/ARCHITECTURE.md (Page performance). 275 tests.

## 2026-10-25 — Core holdings and trade risk

### Added
- **Core (long-term) holdings.** Trade → Manage has a "Long-term (core) holding" checkbox. Core positions are tagged in Positions, raise no "no protective stop" warning (footer and Telegram), and are left out of trade risk and exposure. Saved in the `core_symbols` setting.
- **Trade risk summary.** The Positions header shows risk to the working stops across trades ($, R, % of account), how many trades have no stop, and exposure %. The tooltip lists the no-stop symbols, exposure by sector and the core share. Labelled as an estimate: gaps go through stops.
- **Trade risk after** on the entry preview: current trade risk plus this order.

### Fixed
- Demo ticks now carry the same position annotations (opened date, core tag, risk summary) as book pushes.

275 tests.

## 2026-10-25 — Phone header menu, clearer chart chips, heavier stop lines

### Changed
- **Phone app bar is one row when connected.** Settings and Disconnect moved into a `⋯` menu; the connection dot lives in the status line. Disconnect in the menu says when it would cancel a pending IB login and needs a second tap.
- **Chart chips name every chart.** `RKLB D · RKLB 5m · SPY D · QQQ 5m`, with a pin icon on pinned charts, on one row.
- **Your lines stand out.** Working sell stop 3 px, average cost (brighter) and trail 2 px; studies and levels stay at 1 px.

## 2026-10-25 — IB login waits for the phone, phone status line, Trade tab follows the position, currencies

### Fixed
- **Live login no longer gives up on the phone approval.** Connect (and the resume after a desk restart) waited 150 s for Gateway, then said it did not finish logging in. The IBKR Mobile push often takes longer, and the natural next step, Disconnect then Connect, restarted Gateway and cancelled the push. Now a live login waits as long as the Gateway unit runs, says it is waiting on IBKR Mobile, and sends up to 3 Telegram reminders 15 min apart. Paper keeps the 150 s limit. `gateway.approvalSince` tells the page.
- **Stop / Disconnect ask first while a live login is pending.** The first click turns the button into "Cancel IB login?"; a second click within 5 s goes through.
- **Currencies.** A GBP or EUR holding's Open and Day P&L show in its own currency (£, €). Its R, Acct %, risk and locked R are converted to dollars at IB's `ExchangeRate` account value (the live account sends it as `$LEDGER-ExchangeRate`). The Positions "Unrealized" total is now IB's dollar figure, not a sum that mixed pounds into dollars. IB's per-position day P&L is in the holding's currency (checked: VWRP −£13.20 = −0.12 × 110).

### Added
- **Phone status line.** The desktop status bar is hidden on phones; a line under the app bar now shows mode, orders on/off or the login wait, quote age or why entries are blocked, and the session. Tap for the full status.
- **Trade tab follows the position.** Entry when flat, Manage when holding; switches on symbol or holding change only.

274 tests.

## 2026-10-25 — Day P&L per position

### Added
- **Day P&L column on Positions.** Today's P&L on each holding, sortable, with R on hover. In live it is IB's per-position daily P&L (`reqPnLSingle`, one stream per held conId, cancelled when the position closes and renewed on reconnect), so it matches the account's Day P&L. When IB has sent nothing yet, and in the demo book, the desk estimates it: shares held overnight from yesterday's close, shares bought today from their fill. 271 tests.

## 2026-10-22 — Phone chart chips name pinned charts

### Fixed
- **Phone chart chips.** The chips read `1 day · 5 min · 1 day · 5 min`. The second daily was the pinned SPY chart, so picking it looked like the desk's symbol showing the wrong daily. A pinned chart's chip now names its symbol (`SPY · 1 day`).

## 2026-10-21 — Trade marks on pinned charts

### Fixed
- **My trades on pinned charts.** A chart pinned to a symbol other than the desk's showed no fill arrows or stop marks. The desk now sends each pinned chart its own marks (`paneMarks`). Checked that marks land on the right bar on every timeframe, 1 min to monthly. ([9eb4d85])

## 2026-10-21 — ½R breakouts, % stops on breakouts, VWAP trail

### Added
- **½R opening range breakouts.** The ½R button now works for the 1 and 5 min ORH entries. New hotkey actions `buy_orh_1_50` / `buy_orh_5_50` (no default keys); F8 / F9 stay 1R. Alerts can run them too. ([86af71a])
- **% of price stop on breakouts.** The ORH stop list offers 0.5%, 1%, 2% and Custom %, taken under the trigger (ORH + 1¢). While flat the stop may sit over today's last, since the attached stop works only after the buy fills. While holding shares the same stop would sell them at once, so the order is refused with a clear message. ([86af71a])
- **VWAP trail.** New Trail mode: the stop follows today's VWAP minus 1¢, with an optional ATR cushion, up only. Moves only in regular hours. Quote streams now request IB generic tick 233 (RT Volume), which carries IB's running VWAP. ([86af71a])

## 2026-10-20 — Sortable, scrolling book tables

### Changed
- **Positions, Orders and Fills scroll and sort.** The three tables scroll in one list instead of paging (1/2), with the header row pinned. Click any column header to sort: up, then down, then back to the desk's order; empty values last; the choice is remembered per table. Frontend only. ([392cc99])

## 2026-10-18 — Market-on-open entry, % of price stop, stop %

### Added
- **Buy at the open (market-on-open).** New choice in Trade › Entry: a market-on-open buy (MKT, TIF OPG) that fills in the opening auction, sized to 1R or ½R off the ask, with a GTC stop at % of price or under the 3-day low attached. Low of day and half range stay regular-hours stops, so the open does not offer them. Refused from 9:28 New York to the close on a trading day; sent after the close it waits for the next open. Hotkey actions `moo_100_*` / `moo_50_*` (no default keys). A gap up fills higher than the preview and risks more. ([374aa22])
- **Cash on the top bar.** Next to Net liq: the account's cash (IB total cash value), red when negative. ([eaea663])
- **Trading capital = cash balance.** New Settings switch (per mode): when on, trading capital follows the account's cash and updates as it changes, so 1R and the max position size move with it. No free cash blocks new entries; exits always work. ([eaea663])
- **% of price stop.** New stop choice for "Buy now" and "Buy at the open": the stop sits a set % under the entry (1% on a $100 stock = $1 a share). Set the % in the Entry panel, or pick 0.5%, 1%, 2% or Custom % in the Protective stop list; it is saved. Shares = risk ÷ (entry × %), held under the position caps, and shown in the order preview with a new Stop % line. Hotkey actions `buy_100_pct`, `buy_50_pct`, `moo_100_pct`, `moo_50_pct` (no default keys). ([d95a2a2])
- **Stop % on positions.** The Positions table and the Trade panel show the stop's distance from the average cost: $100 cost with a $99 stop is 1%. When the stop is over cost it shows `+` in green. ([374aa22])

## 2026-10-17 — Gateway alerts, weekend prices, Bought dates

### Fixed
- **Positions priced at cost when the market is closed.** On weekends and overnight IB sends no last trade for some symbols (KO, DBC, SGOV, SXRC), so their Last fell back to the average cost and Open P&L and R read 0. Last now uses IB's close until a trade prints. A close never counts as a fresh price, so entries stay blocked on it. ([1f0383f])
- **Bought dates reset by a reconnect.** A Gateway that logs back in reports ready a moment before IB streams the positions, and that empty moment erased every Bought date. A position now has to be missing for 2 minutes before its date is dropped. ([1f0383f])
- **One "Gateway down" alert per outage.** Every failed reconnect restarted the 2-minute check, so a long outage sent the same Telegram message every 30 minutes (about 12 on 2026-10-17). Now: one alert after 150 s, one reminder every 3 hours while it stays down, and "Gateway is back" on recovery. ([0f9ff90])

### Changed
- **Logged-out Gateway is named.** When reconnects keep timing out with the API port open, the Gateway is stuck logged out (another login with the same username, or IB's reset) and retrying cannot fix it. The alert says so and gives the fix: Disconnect, then Connect, and approve the login in IBKR Mobile. ([0f9ff90])

## 2026-10-16 — Live trading, IBKR API audit, safety hardening

### Added
- **Currency tag on non-USD holdings.** A position that trades in another currency (VWRP in GBP) shows a small currency tag next to its symbol; its prices and P&L are in that currency, not dollars. ([a992574])
- **Fills survive a desk restart.** On connect the desk reloads today's executions from IB, with their realized P/L, newest first. Fill times are New York time (they were the server's UTC). ([5f4e6fe])
- **P/L on fills.** The Fills tab has a P/L column: each closing fill's realized P&L (IB's figure, net of commission; the demo book's own in Demo). Opening fills show —. ([d0df0c6])
- **Bought date on positions.** New Bought column (for example "Oct 14") next to Day. From the desk's own fills; a position bought outside the desk shows the day the desk first saw it. ([a6f90a6])
- **Phone account summary.** The Book tab on a phone shows net liq, day P&L (and R), unrealized, realized, buying power and cash, which the app bar has no room for. ([5063976])
- **Pre/Post price on daily charts.** On D, W and M charts, outside 9:30–16:00 New York, the latest trade shows as a dotted orange line labelled Pre or Post on the price axis, like TradingView. ([8063b55])
- **Close all needs typing.** The Close all button and Ctrl+Q open a dialog; the order goes only after you type `Close all`. The server refuses a Close all without that confirm, so no key, custom button or alert can fire it alone. ([d48e038])
- **Kill switch: cancel all orders except stops.** New hotkey action (Exit group, no default key): cancels every buy and sell limit on every symbol and leaves protective sell stops working. ([fc62c1b])
- **Key-press-to-fill timing.** The page stamps every order with its key-press time and shows desk and total time on the toast. The audit log records press, receive and send-to-IB times; fills carry the time since the order went to IB. ([6828add])
- **Live trading** behind a server switch (`DESK_LIVE_UNIT`, `DESK_LIVE_ACCOUNT`). ([6f8b78f])
  - Paper or Live in Connect; typing `LIVE` unlocks Connect live; the other Gateway is logged out first (IB shares market data between the two).
  - Live accepts exactly the configured account; a reconnect into anything else stops for good. Ports must match the mode.
  - Live guard on the server: every live buy needs the red confirm card and stays under the live cap (default $5,000 per order, 2,000 shares).
  - Sizing and kill-switch settings stored per mode; live starts at capital = balance, risk 0.25%.
  - LIVE frame, `LIVE · U…` pill, `LIVE` tab title, red confirm card; Telegram messages start `LIVE ·`; 2FA prompt on Telegram.
  - `ibgateway-live.service` and `live.ini.template` (read-only API to start); polkit rule and watchdog cover the live unit.
- **4h chart preset.** ([2ee927c])
- **Breakeven stop.** Manage › Move the stop › Breakeven (stop at average cost, GTC) and an assignable `stop_be` hotkey. ([130d5e7])
- **Stop trigger hours.** Settings › Stops trigger: regular hours only, or extended hours too. Stays GTC either way; also updates stops already at IB. ([2a5a38a])
- **Alerts that act.** An alert can buy (ORH 1/5, 1R/½R with a LOD, midpoint or 3-day-low stop), run a custom button, cancel unfilled entries or send a position check; trading actions ask first (Send / Drop card, 2 minutes). Repeating alerts; time-of-day alerts; presets at 10:30 and 15:45; alert chime. ([428e080])
- **Custom buttons.** Named lists of up to 6 steps (sell %, move stop, trail on 10/20 EMA, cancel entries, flatten) with optional hotkeys, run in order on the server. ([8b9e7f4])
- **Chart studies.** Anchored VWAP (click a bar, up to 5 per symbol), Donchian 20, Keltner bands, day midpoint. ([b5fc962]) Per-average label and line toggles. ([85ca6ac])
- **Telegram categories.** Turn each alert category on or off in the Alerts tab. ([6e1a798])
- **Four-chart grid.** Each chart follows the desk or is pinned to a symbol; charts 3 and 4 start on SPY and QQQ. ([650ac54])
- **Price alerts to Telegram.** Levels, ORH breaks, % change, RVOL; checked every second on the server; chart bell and alert lines; automatic ORH alerts for EP gappers. ([962ab01])
- **Charts and watchlist context.** Levels menu (prior day H/L/C, open, premarket H/L, 52-week high, RS line vs SPY with RS-high dots, my trades); Shift+drag measure; Auto price scale; watchlist column picker, heat colours, HALT tag; gap, EMA distance, breakout age, float, short %, sector; New York session clock. ([fb34d5c])
- **NYSE calendar.** Holidays and 1 pm early closes by rule, checked against the 2025 and 2026 schedules. ([d2deb13])
- **EP gappers list** from the EP Desk scanner, each name once a day; Refresh asks EP Desk to rescan. ([a96d2c8], [b096e1c])
- **Telegram alerts** for fills, stop hits, long Gateway drops, refused reconnects, failed connects, positions without a stop, stale feed and the kill switch. ([a96d2c8])
- **Days in trade**, breakeven mark and locked R on positions. ([a96d2c8])
- **Volume average.** Yellow 50-bar average on volume. ([55d26c5])

### Safety
- **Adds keep the held position protected.** An add sends a separate GTC stop for the shares already held, before the entry; the attached stop covers only the new shares. A buy that never fills can no longer take the old position's stop with it. ([800a191])
- **Every attached stop is GTC.** `buy_10`, `freeroll` and `test_open` used DAY stops for the whole position. ([800a191])
- **Trail and drag move every stop at a price together**, so the two stops an add leaves behave as one. ([800a191])
- **Part-filled entries.** The attached stop is cut by the unfilled shares. ([75eb620], corrected in [c4fd4a0])
- **Fresh position count before sells.** Every sell, and every replacement after a confirmed cancel, asks IB for its position count first. ([75eb620])
- **Double press.** An identical buy within the window (setting, default 2 s, 0 = off) is refused; recorded only after a successful send. ([75eb620], [880936c])
- **Live, fresh quotes for entries.** The desk requests live data explicitly and records each symbol's data type; delayed or frozen quotes block entries at any hour; quote age is checked 4:00–20:00 against Max quote age (setting, default 15 s). Exits never held back. ([880936c])
- **Loud rejections.** IB order errors (110, 201, 103 and others) raise a reject in plain words plus IB's text: Telegram (Order rejections), the Log, a toast and a chime. A Gateway drop also chimes. ([75e3363])
- **Tick rounding in the safe direction.** Buy limits round up; stops and sell limits round down; $0.0001 ticks under $1; Decimal arithmetic, so `$10 ÷ (1.07 − 1.06)` sizes 1,000 shares, not 999. ([7a38595])
- **Order-safety gaps that could leave or hide a short.** ([8873a51], PR #3)

### Fixed
- **Quotes IB refused before the desk switched to delayed data stayed empty.** On the switch, every stream that never got a price is reopened after 3 s. VWRP was the case: refused first, then never resent. ([19c070b])
- **No live quotes for London-listed holdings** (VWRP, IUAA, IGLN, SXRC). The desk asked IB for every symbol as a SMART/USD stock, which IB does not know for these ("No security definition"). Held symbols now use IB's own contract from the position report (by conId) for quotes and orders. ([d0df0c6])
- **Desk would not start once RKLB was off every watchlist.** The demo book priced only listed symbols, then read RKLB's price for its demo position and crashed. The server tests caught it and the deploy stopped before restarting the desk. The demo symbols and the active symbol now always get a price. ([cc24866])
- **Settings could not be closed on the phone.** Dialogs now keep their title bar (with ✕) and their Save / Cancel buttons fixed on screen, clear of the iPhone status bar and home indicator; only the middle scrolls. ([5063976])
- **Bracket trim cut too deep.** The first trim cut an add's stop down to the fill, leaving the shares held before the add unprotected. Now it subtracts only the unfilled shares. ([c4fd4a0])
- **Reconnect after the nightly Gateway restart.** The reconnect could take the socket while Gateway was still logging in and wait forever; each attempt is now bounded to 60 s and retried. ([378a789]) The drop handler starts the reconnect before any cleanup, and the 5 s watch loop restarts one if none is running. ([5efeb6a]) A missing audit message on connect/disconnect events crashed the reconnect. ([2e099dd])
- **Kill switch on restart.** Positions without a price counted at 0, so the day looked like −11R and the switch locked on every restart. It now waits for a priced book and remembers the lock per mode and day. ([fd4a31b])
- **Positions with no quote.** A position in a symbol on no list showed last 0 and a loss of its whole value; every open position now streams a quote. ([bedf29b])
- iPhone home-screen app: full screen with an opaque status bar; notices above the tab bar; taps pass through notices. ([250ae61], [e47d9e1], [4609675], [7000dce])
- Preview card: close button; no hover previews on touch screens. ([63ccbfb])
- Chart header: no hover reflow, fixed-width readouts, wraps to two rows at most, compact chips on narrow charts. ([dd627c5], [b2134a7], [a608ad4], [a8a5441], [9898432], [eb61cc8], [0eab7de], [7c8483f])
- Dropdown menus with squeezed labels; layout menu and watchlist wrapping; short watchlist button labels. ([08e30f2], [d098a1e], [c1f0858])
- No RS line on SPY itself. ([fef4203])
- Phone: book tables scroll sideways with the symbol pinned; a book row opens Trade. ([a8e06c2])
- Chart news markers start hidden. ([9c5458b])

### Ops
- **Tests never touch the live database.** `DESK_DB` sets the desk's database path; the test suite points it at a fresh temporary file. Two tests used to open the live database on the server. ([d0df0c6])
- **Hetzner hardening**: Cloud Firewall `desk-fw` with no public SSH (SSH over Tailscale), password SSH off, OS updates and reboot, Hetzner Backups on.
- **Tailscale hardening**: server key expiry off, VPN On Demand on the iPhone, stale devices removed, ACL with `tag:desk`.
- **Backups**: nightly on the server (14 days, private), pulled to the PC daily (30 kept). ([27a15e2])
- **Watchdog timer** (desk down, Gateway start limit), asks again after 30 s so a deploy is not an alarm. ([a96d2c8], [9ebfd24])
- **One-command deploy**: `tools/deploy_server.sh`. ([a96d2c8])

---

## 2026-10-15 — Server desk

### Added
- **Connect by Paper or Live**, not by port. With `DESK_PAPER_UNIT` set, Connect starts the IBC-managed Gateway and waits up to 150 s for its login; Disconnect stops it. A desk restart reconnects only if it was left connected. Connect runs in the background; a Disconnect during login cancels it cleanly. ([dcd9531])
- `deploy/hetzner`: systemd units, polkit rule, IBC config template. The built page talks to its own origin (https and wss behind Tailscale serve). ([dcd9531])

### Docs
- README: server setup and the Paper/Live connect. ([4be9e47]) README: the 2 s confirmed-cancel wait. ([eaba0c2])

---

## 2026-10-14 — Workspace redesign and phone

### Added
- **Workspace redesign**: app bar with account metrics, watchlist column, symbol bar, charts and book in the middle, trade panel on the right, status bar. **Entry planner** (entry × size × stop basis) with a live preview from the desk's own planning code. Flatten and Close all in the book footer with a protection summary. Midnight palette. ([436c7e0])
- **Phone layout**: one full-screen tab at a time with a bottom tab bar; 16 px inputs; safe areas. ([1e05580], [7371186])
- **Reset chart view** button and Insert key. ([201f57f])
- The desk serves the built page itself; Tailscale addresses can open the socket; account panel width saved. ([7fbbc72])

### Safety
- Reconnect checks the login is paper on every connection, not only the first.
- A replacement sell waits up to 2 s for IB to confirm the old orders are cancelled, and is refused if it cannot, if an old sell filled meanwhile, or if the position no longer covers it (was: sent after 400 ms regardless).
- The Massive key moved to an Authorization header; errors are sanitized so the key never reaches logs or the page. ([b067c5e])

### Fixed
- **Dragged stops** show where IB holds them (listen to IB's open-order echo, since a price-only modify sends no status). ([bda1a90]) The dropped line holds until the book confirms it. ([8daabdc])
- **Orders from the phone**: message ids no longer use `crypto.randomUUID` (secure contexts only); the page is served with `no-cache`. ([cdf0f16])
- **One symbol's bars under another** after a fast symbol switch; the chart clears while a new symbol loads. ([4627b2b], [3d754c6])
- **Trendline crash** ("Maximum call stack size exceeded"); each chart now sits in an error boundary. ([015c955])

---

## 2026-10-13 — First release

### Added
- **The desk**: a local, long-only IBKR paper desk with a demo book, FastAPI backend on ib_async and a React page. Paper orders on one socket, never replayed. ([1871240])
- **Charts**: daily (10/20 EMA, 50 SMA) and intraday (9 EMA, VWAP, opening range); timeframe menu with presets and any bar size or range; extended hours per chart; New York time axis. ([d4e5246], [70cd673], [e7e14d6])
- **Breakout entries**: ORH 1/5 min buy stop-limits with an attached stop, sized to 1R. **Risk entries**: 1R and ½R with low-of-day, midpoint or 3-day-low stops. ([d4e5246], [3f79edc])
- **Trailing stops**: chandelier, ATR, moving average; every 10 s; raise only. ([d4e5246])
- **Order preview** on hover and optional confirm mode. ([d4e5246])
- **Risk from capital × %** (1R), max position % setting. ([11e0f99], [dd8f1e5])
- **Resizable layout**: 1 or 2 charts, draggable dividers, maximise, no-scroll panels with paging. ([d14fcec], [91bc5ca], [11e0f99])
- **Massive news** on charts with sentiment markers, News tab, filters. ([d14fcec])
- **Kill switch** (max daily loss in R, max losing trades), **audit log** (async writer, Log tab, CSV export), **extended hours**, faster order path (p50 10 ms → 0.08 ms). ([70cd673])
- **Orders tab** (Open / Done today) and count badges. ([11e0f99])
- **Watchdog** (heartbeat, quote age), **reconnect report**, **IB acknowledgement time**, **hotkey editor**, **chart lines** (horizontal and trend), **saved layouts and pop-outs**, **three stop levels**. ([3f79edc])
- Paper smoke test (`tools/smoke_paper.py`) and order benchmark (`tools/bench_orders.py`). ([70cd673])

### Safety
- Risk buys from flat keep their protective stop; adds protect the new shares.
- Stop drags validated; zero or negative prices and missing quotes refused.
- Old orders cancelled before a new sell on the same symbol.
- Non-paper logins refused.
- WebSocket rejects foreign origins (any web page could otherwise place orders). ([c445253])

### Fixed
- IB streams: contracts qualified before market data (ib_async keys tickers by conId); one subscription per symbol; positions and account values follow IB events. ([c445253])
- Streams IB refused are reopened after 30 s without a price. ([adb3dd8])
- Daily P&L stream on ib_async 2.x. ([e7e14d6])
- Missing previous close and day range filled from daily bars. ([88f385a])

### Merged
- PR #1 `review-fixes`: order-safety fixes, breakout entries, trailing stops, resizable layout, Massive news. ([ab14205])

---

[a992574]: https://github.com/aaronyarm/trading-tool-v2/commit/a992574
[5f4e6fe]: https://github.com/aaronyarm/trading-tool-v2/commit/5f4e6fe
[19c070b]: https://github.com/aaronyarm/trading-tool-v2/commit/19c070b
[d0df0c6]: https://github.com/aaronyarm/trading-tool-v2/commit/d0df0c6
[cc24866]: https://github.com/aaronyarm/trading-tool-v2/commit/cc24866
[a6f90a6]: https://github.com/aaronyarm/trading-tool-v2/commit/a6f90a6
[5063976]: https://github.com/aaronyarm/trading-tool-v2/commit/5063976
[8063b55]: https://github.com/aaronyarm/trading-tool-v2/commit/8063b55
[d48e038]: https://github.com/aaronyarm/trading-tool-v2/commit/d48e038
[fc62c1b]: https://github.com/aaronyarm/trading-tool-v2/commit/fc62c1b
[6828add]: https://github.com/aaronyarm/trading-tool-v2/commit/6828add
[7a38595]: https://github.com/aaronyarm/trading-tool-v2/commit/7a38595
[75e3363]: https://github.com/aaronyarm/trading-tool-v2/commit/75e3363
[880936c]: https://github.com/aaronyarm/trading-tool-v2/commit/880936c
[800a191]: https://github.com/aaronyarm/trading-tool-v2/commit/800a191
[c4fd4a0]: https://github.com/aaronyarm/trading-tool-v2/commit/c4fd4a0
[75eb620]: https://github.com/aaronyarm/trading-tool-v2/commit/75eb620
[2ee927c]: https://github.com/aaronyarm/trading-tool-v2/commit/2ee927c
[6f8b78f]: https://github.com/aaronyarm/trading-tool-v2/commit/6f8b78f
[2e099dd]: https://github.com/aaronyarm/trading-tool-v2/commit/2e099dd
[5efeb6a]: https://github.com/aaronyarm/trading-tool-v2/commit/5efeb6a
[9ebfd24]: https://github.com/aaronyarm/trading-tool-v2/commit/9ebfd24
[378a789]: https://github.com/aaronyarm/trading-tool-v2/commit/378a789
[7000dce]: https://github.com/aaronyarm/trading-tool-v2/commit/7000dce
[4609675]: https://github.com/aaronyarm/trading-tool-v2/commit/4609675
[e47d9e1]: https://github.com/aaronyarm/trading-tool-v2/commit/e47d9e1
[250ae61]: https://github.com/aaronyarm/trading-tool-v2/commit/250ae61
[63ccbfb]: https://github.com/aaronyarm/trading-tool-v2/commit/63ccbfb
[130d5e7]: https://github.com/aaronyarm/trading-tool-v2/commit/130d5e7
[8873a51]: https://github.com/aaronyarm/trading-tool-v2/commit/8873a51
[a8e06c2]: https://github.com/aaronyarm/trading-tool-v2/commit/a8e06c2
[2a5a38a]: https://github.com/aaronyarm/trading-tool-v2/commit/2a5a38a
[7c8483f]: https://github.com/aaronyarm/trading-tool-v2/commit/7c8483f
[85ca6ac]: https://github.com/aaronyarm/trading-tool-v2/commit/85ca6ac
[0eab7de]: https://github.com/aaronyarm/trading-tool-v2/commit/0eab7de
[eb61cc8]: https://github.com/aaronyarm/trading-tool-v2/commit/eb61cc8
[9898432]: https://github.com/aaronyarm/trading-tool-v2/commit/9898432
[d2deb13]: https://github.com/aaronyarm/trading-tool-v2/commit/d2deb13
[a8a5441]: https://github.com/aaronyarm/trading-tool-v2/commit/a8a5441
[a608ad4]: https://github.com/aaronyarm/trading-tool-v2/commit/a608ad4
[b2134a7]: https://github.com/aaronyarm/trading-tool-v2/commit/b2134a7
[dd627c5]: https://github.com/aaronyarm/trading-tool-v2/commit/dd627c5
[428e080]: https://github.com/aaronyarm/trading-tool-v2/commit/428e080
[8b9e7f4]: https://github.com/aaronyarm/trading-tool-v2/commit/8b9e7f4
[b5fc962]: https://github.com/aaronyarm/trading-tool-v2/commit/b5fc962
[6e1a798]: https://github.com/aaronyarm/trading-tool-v2/commit/6e1a798
[d098a1e]: https://github.com/aaronyarm/trading-tool-v2/commit/d098a1e
[fd4a31b]: https://github.com/aaronyarm/trading-tool-v2/commit/fd4a31b
[08e30f2]: https://github.com/aaronyarm/trading-tool-v2/commit/08e30f2
[fef4203]: https://github.com/aaronyarm/trading-tool-v2/commit/fef4203
[650ac54]: https://github.com/aaronyarm/trading-tool-v2/commit/650ac54
[962ab01]: https://github.com/aaronyarm/trading-tool-v2/commit/962ab01
[bedf29b]: https://github.com/aaronyarm/trading-tool-v2/commit/bedf29b
[fb34d5c]: https://github.com/aaronyarm/trading-tool-v2/commit/fb34d5c
[b096e1c]: https://github.com/aaronyarm/trading-tool-v2/commit/b096e1c
[55d26c5]: https://github.com/aaronyarm/trading-tool-v2/commit/55d26c5
[27a15e2]: https://github.com/aaronyarm/trading-tool-v2/commit/27a15e2
[a96d2c8]: https://github.com/aaronyarm/trading-tool-v2/commit/a96d2c8
[9c5458b]: https://github.com/aaronyarm/trading-tool-v2/commit/9c5458b
[4be9e47]: https://github.com/aaronyarm/trading-tool-v2/commit/4be9e47
[dcd9531]: https://github.com/aaronyarm/trading-tool-v2/commit/dcd9531
[cdf0f16]: https://github.com/aaronyarm/trading-tool-v2/commit/cdf0f16
[8daabdc]: https://github.com/aaronyarm/trading-tool-v2/commit/8daabdc
[bda1a90]: https://github.com/aaronyarm/trading-tool-v2/commit/bda1a90
[436c7e0]: https://github.com/aaronyarm/trading-tool-v2/commit/436c7e0
[b067c5e]: https://github.com/aaronyarm/trading-tool-v2/commit/b067c5e
[015c955]: https://github.com/aaronyarm/trading-tool-v2/commit/015c955
[201f57f]: https://github.com/aaronyarm/trading-tool-v2/commit/201f57f
[7371186]: https://github.com/aaronyarm/trading-tool-v2/commit/7371186
[1e05580]: https://github.com/aaronyarm/trading-tool-v2/commit/1e05580
[7fbbc72]: https://github.com/aaronyarm/trading-tool-v2/commit/7fbbc72
[3d754c6]: https://github.com/aaronyarm/trading-tool-v2/commit/3d754c6
[4627b2b]: https://github.com/aaronyarm/trading-tool-v2/commit/4627b2b
[88f385a]: https://github.com/aaronyarm/trading-tool-v2/commit/88f385a
[e7e14d6]: https://github.com/aaronyarm/trading-tool-v2/commit/e7e14d6
[adb3dd8]: https://github.com/aaronyarm/trading-tool-v2/commit/adb3dd8
[ab14205]: https://github.com/aaronyarm/trading-tool-v2/commit/ab14205
[3f79edc]: https://github.com/aaronyarm/trading-tool-v2/commit/3f79edc
[dd8f1e5]: https://github.com/aaronyarm/trading-tool-v2/commit/dd8f1e5
[11e0f99]: https://github.com/aaronyarm/trading-tool-v2/commit/11e0f99
[91bc5ca]: https://github.com/aaronyarm/trading-tool-v2/commit/91bc5ca
[70cd673]: https://github.com/aaronyarm/trading-tool-v2/commit/70cd673
[d14fcec]: https://github.com/aaronyarm/trading-tool-v2/commit/d14fcec
[d4e5246]: https://github.com/aaronyarm/trading-tool-v2/commit/d4e5246
[c1f0858]: https://github.com/aaronyarm/trading-tool-v2/commit/c1f0858
[eaba0c2]: https://github.com/aaronyarm/trading-tool-v2/commit/eaba0c2
[c445253]: https://github.com/aaronyarm/trading-tool-v2/commit/c445253
[1871240]: https://github.com/aaronyarm/trading-tool-v2/commit/1871240
[0f9ff90]: https://github.com/aaronyarm/trading-tool-v2/commit/0f9ff90
[1f0383f]: https://github.com/aaronyarm/trading-tool-v2/commit/1f0383f
[374aa22]: https://github.com/aaronyarm/trading-tool-v2/commit/374aa22
[d95a2a2]: https://github.com/aaronyarm/trading-tool-v2/commit/d95a2a2
[eaea663]: https://github.com/aaronyarm/trading-tool-v2/commit/eaea663
[392cc99]: https://github.com/aaronyarm/trading-tool-v2/commit/392cc99
[86af71a]: https://github.com/aaronyarm/trading-tool-v2/commit/86af71a
[9eb4d85]: https://github.com/aaronyarm/trading-tool-v2/commit/9eb4d85
