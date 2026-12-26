# Feature reference

Everything the desk does, grouped by where you meet it on screen. Each section says what the feature is, how to use it, and the rules it follows. For the reasons behind the order rules, see [ORDER_SAFETY.md](ORDER_SAFETY.md). For keys, see [HOTKEYS.md](HOTKEYS.md).

- [Modes: Demo, Paper, Live](#modes-demo-paper-live)
- [Screen layout](#screen-layout)
- [Charts](#charts)
- [Watchlists](#watchlists)
- [Trade panel](#trade-panel)
- [Entries](#entries)
- [Stops](#stops)
- [Exits](#exits)
- [Trailing stops](#trailing-stops)
- [Custom buttons](#custom-buttons)
- [Order preview and confirm](#order-preview-and-confirm)
- [Risk and position sizing](#risk-and-position-sizing)
- [Book: positions, orders, fills, tape](#book-positions-orders-fills-tape)
- [Price alerts](#price-alerts)
- [Telegram](#telegram)
- [News](#news)
- [EP gappers](#ep-gappers)
- [Watchdog and health](#watchdog-and-health)
- [Kill switches](#kill-switches)
- [Reconnect report](#reconnect-report)
- [Audit log](#audit-log)
- [Settings](#settings)
- [Phone and iPhone](#phone-and-iphone)
- [Session clock and market calendar](#session-clock-and-market-calendar)

---

## Modes: Demo, Paper, Live

| Mode | What it is | Orders go to |
|---|---|---|
| **Demo** | A simulated book with generated prices. What you see before connecting. | Nowhere. Fills are simulated in memory. |
| **Paper** | IB Gateway logged in to the IBKR paper account. | IBKR paper trading. |
| **Live** | IB Gateway logged in to the real account. | The market, with real money. |

**Connect** (top bar) asks for Paper or Live, never a port. The desk maps the mode to host, port and client id from its environment.

- **Paper**: Connect starts the paper Gateway (a systemd unit run by IBC), waits up to 150 s for it to log in, then connects.
- **Live**: shown only when the server is configured for it (`DESK_LIVE_UNIT` and `DESK_LIVE_ACCOUNT`). You type `LIVE` before the Connect live button unlocks. The live login asks for approval in IBKR Mobile; the desk also sends a Telegram prompt. While the Gateway runs, the desk keeps waiting for that approval however long it takes (paper still gives up after 150 s), shows "Waiting for you to approve the IB login in IBKR Mobile", and reminds you on Telegram up to 3 times, 15 min apart. Stop and Disconnect need a second click while a live login is pending ("Cancel IB login?"), because stopping the Gateway cancels the push you are about to approve.
- **One at a time**: IBKR shares market data between paper and live, so the desk logs the other Gateway out before it starts one. Running both gives the paper side error 10197.
- **Disconnect** stops the Gateway, so it stays logged out until the next Connect.
- **Desk restart**: if the desk was connected when it stopped, it starts the same Gateway and connects again on its own.

**Live look**: a red frame around the page, a `LIVE · U…` pill with the account, the browser tab title starts with `LIVE`, a red confirm card, and every Telegram message starts `LIVE ·`.

**Account gate**: Paper accepts only paper accounts (`DU…`/`DF…`). Live accepts exactly the one account named in `DESK_LIVE_ACCOUNT`, and nothing else. A connection or reconnect that lands on any other login is dropped and reconnecting stops for good.

---

## Screen layout

**Desktop**

- **App bar** (top): mode and connect, account metrics (day P&L, unrealized, realized today, net liq, cash, buying power), layout and settings buttons. Cash is IB's total cash value; it shows red when negative (margin).
- **Watchlist** (left; a drawer under 1180 px wide).
- **Symbol bar, charts and the book** (middle). The symbol bar shows last and change, bid / ask, day range, RVOL and ADR (20-session average daily range as a % and in dollars, average high minus low; a held non-USD symbol shows its own currency).
- **Trade panel** (right).
- **Status bar** (bottom): session clock, IB round trip, quote age, order acknowledgement time.

**Charts**: one, two side by side, two stacked, or a four-chart grid, picked from the layout menu. ⤢ on a chart (or double-click its header) shows only that chart.

**Dividers**: drag to resize between charts, charts and trade panel, charts and book, and the watchlist. Double-click resets a divider; arrow keys nudge it.

**Saved layouts** (bookmark button): saves chart count and arrangement, panel sizes, each chart's timeframe and pinned symbol, under a name. Kept in this browser.

**Pop-out charts**: the pop-out button on a chart opens it in its own window for a second monitor. It follows the desk's symbol and answers chart keys only, never order keys.

**No scrolling on desktop**: every list measures its box, shows the rows that fit and pages through the rest (small corner pager; the mouse wheel turns pages). Exception: the Positions, Orders and Fills tables scroll, with the header row pinned on top.

---

## Charts

Built on TradingView's lightweight-charts. Bars come from IB (Paper/Live) or the demo generator.

### Timeframes

Click the chart header's timeframe (for example `5m · 5D`) for:

- Presets: **1m, 3m, 5m, 15m, 1h, 4h, D, W, M** (3m = 5 days; F1 loads 3m for today only).
- Any bar size (1, 3, 5, 15, 30 min; 1, 4, 12 hour; day, week, month) and range (today, 5D, 15D, 1M, 6M, 1Y, 4Y, 5Y).
- **Extended hours** per intraday chart (IB `useRTH=False`). Pre- and post-market bars draw dimmed.

F1–F7 load chart presets on the focused chart (see [HOTKEYS.md](HOTKEYS.md)).

### Pre/Post price on daily charts

Daily, weekly and monthly bars end at the regular close. Outside 9:30–16:00 New York the latest trade shows as a **dotted orange line labelled Pre or Post** on the price axis, like TradingView. Weekends show Post. The line goes away at the open.

### Each chart follows the desk, or is pinned

Each chart follows the desk's symbol, or is **pinned** to its own symbol from the chart's link menu. In the four-chart grid, charts 3 and 4 start pinned to SPY and QQQ. A pinned chart shows none of the desk symbol's orders, position, levels or lines.

### Studies (Studies menu)

- **Daily**: 10 EMA, 20 EMA, 50 SMA.
- **Intraday**: 9 EMA, VWAP, 1 and 5 min opening range lines.
- **Volume**: bars with a yellow 50-bar average (the 50-day average volume on a daily chart).
- **Anchored VWAP**: click a bar to anchor one. Up to 5 per symbol, shown on every timeframe; double-click one to remove it.
- For each average and the volume average, show or hide its **label** (header readout) and its **line**. Hide all labels / Show all. Hiding a line hides its label.

### Levels (Levels menu)

| Level | Where | What |
|---|---|---|
| My trades | All, linked and pinned | Fill arrows and stop placements, from the audit log, for the mode you are connected to (live trades on live, paper trades on paper). Every timeframe, 1 min to monthly; a trade older than the chart's first bar is off the chart |
| RS line vs SPY | Daily | Relative strength line; a dot marks an RS 1-year high before price makes one. Not shown on SPY itself |
| Prior day H / L / C | Intraday | Yesterday's high, low and close |
| Today's open | Intraday | |
| Premarket H / L | Intraday | From IB extended-hours bars |
| 52-week high | All | |
| Day midpoint | Intraday | Half the day's range |
| Donchian 20 | All | Highest high / lowest low of 20 bars |
| Keltner bands | All | 20 EMA ± 2 ATR(10) |

### Lines on the chart

- **Order lines**: every working order, at its price. Drag a stop or limit to move it; one modify goes out when you release. On live, dragging a buy limit up or moving a buy stop shows the confirm card first. The line holds at the dropped price until IB confirms it, snaps back at once if the desk refuses the move, and falls back after 2.5 s if no confirmation comes.
- **Two stops at one price** (after adding to a position) move together when you drag either.
- **Average cost**, **trail level**, **price alerts** (with a bell), ORH lines.
- **Horizontal lines**: PageDown puts one at the crosshair; drag to move. Shown on every chart.
- **Trendlines**: T, then click two points. Shown on the timeframe they were drawn on.
- Double-click any drawn line to delete it; the bin button deletes all of a symbol's lines. Lines are saved per symbol on the server.

### Tools

- **Measure**: Shift+drag shows change, %, bars and R (R uses avg cost minus stop of the open position).
- **Auto**: appears once you drag the price scale; puts it back on auto.
- **Reset view** (circular arrow, or Insert): every bar in range, price scale back on auto.
- **Crosshair sync**: hovering a 5 min bar marks its day on the daily chart, and hovering a day marks its first intraday bar when in range.
- **Header readouts**: OHLC, volume and each study's value, with fixed widths so hovering never reflows the header. The header wraps to two rows at most and goes compact on narrow charts.
- **Error boundary**: if one chart ever fails it shows "Reload chart"; orders and the other charts keep working.

---

## Watchlists

- Several lists, picked from a menu. **Main** and **Markets** can be cleared but not deleted. New list, Clear list and Delete list (Delete and Clear take two clicks).
- **Symbol search**: press `/`. Shows recent and watchlist symbols.
- **Live prices for up to 80 symbols.** Priority: the active symbol, positions, alert symbols, **Markets**, **Main**, your other lists, then EP gappers (newest first). A symbol past the cap shows `—`; clear old EP gappers to free streams.
- **Columns** (column picker; sort by any shown column):

| Column | Meaning |
|---|---|
| Chg | Change today |
| Gap | Today's open vs yesterday's close |
| RVOL | Volume today vs the 20-day average |
| ADR | Average daily range, 20 days |
| Float | Float shares (from EP Desk) |
| Short | Short interest, % of float (from EP Desk) |
| Sector | Sector (from EP Desk) |
| 10E / 20E | Distance from the 10- / 20-day EMA |
| BO | Sessions since the last close at a new 20-day high (0 = today) |
| 52wH | Distance from the 52-week high |

- **Heat**: the left edge of each row is coloured by change or RVOL.
- **HALT** tag when IB reports a halt or a LULD pause.
- Count badge on symbols with open orders; 30-day sparkline; last-price flash; day-range bar.
- Every open position gets a live quote even if it is on no list.

---

## Trade panel

Tabs: **Trade**, **Manage**, **Trail**, **Ticket**, **News**. The chosen tab is remembered.

- **Position header**: shares, average, P&L, R, days in trade ("In trade"), breakeven mark (BE) and locked R.
- **Entry planner** (Trade): pick the entry (now, at the open, ORH 1 min, ORH 5 min), the size (1R or ½R, breakouts included) and the stop basis (low of day, midpoint, 3-day low, % of price). The preview under it comes from the desk's own planning code and refreshes every second, so the size shown is the size sent. One click sends.
- **Manage**: move the stop (low of day, midpoint, 3-day low, breakeven), scale out (33% and 50% near the last with the rest stopped at low of day, 70% with the rest stopped at cost), flatten.
- **Trail**: per-symbol trailing stop setup (see [Trailing stops](#trailing-stops)).
- **Ticket**: a manual order: side, shares, type (MKT, LMT, STP, STP LMT) and price.
- **News**: latest stories for the symbol.

---

## Entries

All entries are long only. Each one is sized from your risk unless it says otherwise, and carries a protective stop.

| Action | Order | Stop | Size |
|---|---|---|---|
| ORH 1 / 5 min (F8 / F9; ½R: `buy_orh_1_50` / `buy_orh_5_50`, no default keys) | Buy stop-limit 1 cent over the 1 or 5 min opening range high; limit 0.5% higher (at least 5 cents). Regular hours only | Low of day, midpoint, 3-day low, or % of price under the trigger (Settings › ORH stop, or Entry › Protective stop). The % stop may sit over today's last while flat (it only works once the buy fills); holding shares, it must be under the last or the order is refused | 1R / ½R |
| 1R / ½R, low of day | Limit at the ask | 1 cent under the low of day | 1R / ½R |
| 1R / ½R, midpoint | Limit at the ask | Half the day's range | 1R / ½R |
| 1R / ½R, 3-day low | Limit at the ask | 1 cent under the lowest low of the last 3 sessions | 1R / ½R |
| Buy $10 risk | Limit 1 cent over the ask | $1 under the limit | $10 risk, at most 10 shares or $5,000 |
| Freeroll add | Limit 0.3% over the ask | At the typed price | Sized so a stop at that price closes the whole position at breakeven: the open gain on the shares held pays for the new shares' loss |
| Test buy at the open | Market-on-open | At the typed price | $20 risk |
| 1R / ½R, % of price | Limit at the ask | The set % under the limit, rounded down (Entry › Protective stop: 0.5%, 1%, 2%, or Custom % with a typed value; saved; 1% on a $100 stock = $1 a share) | 1R / ½R: shares = risk ÷ (entry × %), capped by position %, shares and dollars |
| 1R / ½R at the open (Entry › Buy at the open) | Market-on-open (MKT, TIF OPG): fills in the opening auction. Refused from 9:28 New York to the close on a trading day; sent after the close it waits for the next open | % of price, or 1 cent under the 3-day low. Low of day and half range are regular-hours stops and are not offered before the open | 1R / ½R, sized off the ask now (the last if no ask). A gap up fills higher and risks more than the preview |

**Rules every entry follows:**
- Limit prices round **up** onto the tick; stops round **down** (1 cent at $1 and above, 0.01 cent below $1).
- The entry is a DAY order that may fill outside regular hours (except ORH, which is regular hours only, and the open test).
- The attached stop is **GTC** and linked to the entry. It waits until the entry fills and is cancelled with it.
- **Adding to a position you already hold**: the shares you hold get their own GTC stop, sent first; the attached stop covers only the new shares. If the add never fills, the old shares keep their stop.
- **Partial fill**: if an entry ends part-filled, its attached stop is cut by the shares that never came.
- Before sending: size caps, the kill switch, quote health, and (live) the confirm and the live cap. See [ORDER_SAFETY.md](ORDER_SAFETY.md).

### Armed opening-range entries

An ORH entry needs the opening range, so by hand it can only be sent after 9:31 or 9:35, one symbol at a time. An **armed** entry is the same order, asked for ahead of time.

- **Arm it**: Entry › Breakout over the 1-min or 5-min opening range. Until the range is set the button reads **Arm SYMBOL · 5 min · 1R**. Arm any time before the range ends (evening, premarket, the first minutes of the session), or after the close for the next session. Between the end of today's range and the close, arming is refused: the ordinary ORH buy does the job. Up to 10 a day, one per symbol and range.
- **What goes out**: 2 seconds after the range ends the desk reads that session's regular-hours 1-minute bars and sends the usual ORH order for the entry's symbol: buy stop-limit one cent over the range high, limit 0.5% higher (at least 5 cents), regular hours only, with its attached GTC stop. The desk stays on the symbol you are looking at.
- **Stop**: the saved ORH stop, read from the range. Low of day = the range low, midpoint = the middle of the range, each one cent under; 3-day low and % under the trigger as usual. Fixed when the order goes out. Shares are 1R or ½R over trigger minus stop, under the position cap.
- **Skipped** when the stop would be further under the trigger than *Widest stop* (default 5%), when price is already over the high or under the stop, when the symbol already has a buy stop-limit working, or when you already hold the symbol (armed entries open new positions; add with Buy ORH). You are told why.
- **Cancelled** when the range low breaks before the high (default on), or when still unfilled at the cancel time (default 10:30 New York). Both in Settings.
- **Missed** when the range could not be read within 2 minutes, or the desk was not connected in that mode at the time. A late order is never sent.
- **Live**: arming is your confirm, so it takes a second press, and the order then goes out with no confirm card. Every other check (kill switch, quote health, live caps) runs when it is sent.
- **Armed entries list** under the button: status, the trigger, limit and stop once sent, ✕ to cancel (a working order is pulled too), "clear finished". Telegram (Price alerts) and the Log report each outcome.

---

## Stops

Every stop level is one of three, one cent under:

1. **Low of day.**
2. **Half the day's range** (midpoint).
3. **3-day low**: the lowest low of the last three sessions, today included.

Plus **breakeven** (your average cost), **daily 10 / 20 EMA** (custom buttons and trails), and any price you drag a stop line to.

A stop key moves the stop that is already there: the order keeps its number, and the shares are never without a stop. Several stops all move, and together they cover the whole position. With no stop yet, it places one GTC stop for the whole position. The symbol's other working orders are cancelled, after the stop has moved. If IB refuses, the old stop stays and you are told on the page and on Telegram. A stop placed outside the desk is counted but never touched.

**Stops trigger** (Settings): regular hours only, or extended hours too. Either way the stop stays working (GTC); this only sets when a price can set it off. Changing it also updates the sell stops already working at IB.

A stop is refused if the price is already through it.

---

## Exits

| Action | What it does |
|---|---|
| Sell 33% | Limit 1% under the last; cancels the symbol's orders first, then stops the rest one cent under the low of day (or keeps the old stop if it was higher). If no low-of-day stop can be placed (no range yet, or the price is through it), the sell still goes and the unprotected alert speaks up |
| Sell 50% near the last | Same, for half |
| Sell 70%, stop the rest at cost | Sells 70% at the bid minus 10 cents; stops the rest at your cost |
| Flatten | Sells the whole position and cancels the symbol's orders |
| Cancel | Cancels the symbol's working orders |
| Cancel all orders except stops | Kill switch: cancels every buy and sell limit on every symbol; protective sell stops stay |
| **Close all** | Cancels every order (stops included) and sells every position at market. **Needs `Close all` typed in a dialog**; the server refuses it without that confirm |
| Trim at click | Arm it, then click a price on the chart: sells there |

**Rules:**
- Exits never wait for the confirm card and are never blocked by the kill switch, the feed watchdog or the live guard.
- A sell can never be larger than the position. Resting stops shrink when a sell takes shares.
- A sell that replaces working orders waits for IB to confirm the old ones are cancelled (up to 2 s). It is refused if the cancel is not confirmed, if an old sell filled meanwhile, or if the position no longer covers it. This prevents two sells filling into a short.
- Before every order the desk checks that IB's share count matches the fills it knows. If not, it sends nothing, keeps your stops and tells you both counts (see [Order safety](ORDER_SAFETY.md#one-trusted-share-count)).

---

## Trailing stops

Per symbol, in the Trail tab:

| Mode | Level |
|---|---|
| Chandelier | Highest high of N days minus k × ATR |
| ATR | Last minus k × ATR |
| Moving average | EMA or SMA of N days, with an optional ATR cushion |
| VWAP | Today's VWAP (IB RT Volume) minus 1 cent, with an optional ATR cushion. Moves only from 9:30 New York to the close; outside those hours, or before IB sends a VWAP, the stop stays where it is |

The trail checks every 10 seconds and only ever **raises** the stop, never through the last. If a trailed position has no stop, it places one. It raises **every** sell stop on the symbol, not only the largest. Trails are saved on the server, one set per mode: a trail set on paper never runs on live.

---

## Custom buttons

Named step lists (up to 6 steps) with an optional hotkey. Steps run in order on the server through the normal order path; the first refused step stops the rest.

| Step | Does |
|---|---|
| Sell N% | Sells that share of the position at the bid; stops shrink to what is left |
| Stop at … | Moves the protective stop to cost, low of day, midpoint, 3-day low, 10 EMA or 20 EMA. Moves the working stop so an earlier sell stays working |
| Trail on … | Trails the stop on the daily 10 or 20 EMA, or turns the trail off |
| Cancel entries | Cancels working buy orders for the symbol |
| Flatten | Sells the whole position |

With confirm mode on, a button needs a second click or key press.

---

## Order preview and confirm

- **Hover** any order button (desktop) to see the plan: each order line, shares, value, % of trading capital (the base the max position % caps against; % of net liq on hover), risk in $ and R, stop distance against ADR, and when the stop can trigger. Touch screens skip hover previews.
- **Confirm before sending** (Settings): every order shows the plan first; Enter sends, Esc drops. Flatten, Cancel, Cancel all except stops and Close all never wait for it.
- **Live**: every buy shows the red confirm card, whatever the setting. The server refuses a live buy that did not come from the card.
- The order toast shows the desk's own time and the total time from key press to acknowledgement.

---

## Risk and position sizing

- **1R = trading capital × risk %.** Capital 0 means the whole balance. Capital never counts for more than the real balance (IB net liquidation).
- **Trading capital = cash balance** (Settings switch, per mode): capital follows the account's cash (IB total cash value) and updates as it changes, so 1R shrinks as cash is spent. Negative or zero cash counts as no capital and blocks new entries; exits always work.
- **Shares = floor(1R ÷ (entry − stop))**, computed without float drift.
- **Max position %**: a risk buy never builds a position larger than this share of trading capital (default 25%, 100 = no cap). With a wide stop it can risk less than 1R; the preview shows the real R.
- **Size caps**: max shares and max order value per buy order. Live has its own caps (defaults 2,000 shares and $5,000).
- **Per-mode settings**: trading capital, risk %, max position %, max shares, max order value and the kill-switch limits are stored separately for paper and live, so paper sizing never sizes a live order. Live starts at capital = balance and risk 0.25%.

---

## Book: positions, orders, fills, tape

- **Sorting and scrolling**: Positions, Orders and Fills scroll in one list (no pages; the header row stays on top). Click a column header to sort by it: up, then down, then back to the desk's order. Empty values sort last. Each table remembers its sort in the browser. Trend sorts above both EMAs, then under the 10 EMA, then under the 20 EMA.
- **Core holdings**: tick "Long-term (core) holding" in Trade → Manage for a position you hold with no stop by design (an ETF, a dividend stock). It gets a `core` tag in Positions, no "no protective stop" warning (on the desk or Telegram), and stays out of trade risk and exposure. Saved on the server (`core_symbols`).
- **Trade risk** (Positions header, desktop): risk to the working stops across your trades in $, R and % of the account, how many trades have no stop, and exposure as % of the account. Hover for the no-stop symbols, exposure by sector and the core share. An estimate: a gap through a stop loses more. The entry preview adds **Trade risk after** (current trade risk plus this order's R).
- **Chart lines**: your own lines are drawn heavier than studies and levels: a working sell stop at 3 px, average cost, trail and other orders at 2 px, everything else at 1 px.
- **Positions**: a currency tag on any holding that does not trade in USD (its prices and P&L are in that currency and shown with its symbol, e.g. £; its R, Acct % and risk are converted to dollars at IB's exchange rate; the Unrealized total is IB's dollar figure), bought date and days in trade (from the desk's fill log; a position bought outside the desk shows the day the desk first saw it; a reconnect keeps the date), shares, average, last (the close when the market is shut and nothing has traded), P&L, **Day P&L** (today's P&L on the holding, R on hover: in live it is IB's own per-position figure, so the rows add up to the account's Day P&L; without one the desk estimates it, shares held overnight from yesterday's close and shares bought today from their fill), R, **Realized** (today's realized P&L on the symbol, partial sells net of commission; IB's per-position figure in live, otherwise the sum of today's closing fills) and **Unrealized** (open P&L on the shares held; IB's figure in live), Acct % (share of the account), **Size** (position value, shares × last: 100 shares at $1 is $100; in the holding's own currency, sorted by dollar value), protection status (positions without a stop are flagged, and so are the shares a too-small stop leaves uncovered; the risk columns count only covered shares), **Stop %** (stop distance from the average cost: $100 cost with a $99 stop is 1%; `+` and green when the stop is over cost), **Open risk** (what the stop would lose against the average cost, (average − stop) × shares, in the holding's own currency; it shrinks as the stop is raised, and shows `+` and green for the profit a stop over cost locks in; the total adds only trades still at risk), **Risk** (last price down to the stop, in R), breakeven / locked R. A row opens the Trade tab on the phone. The Trade panel leads with **Entry** when you are flat and **Manage** once you hold shares; it switches when the symbol or the holding changes, so a tab you pick by hand stays until then. Ticket is never switched away.
- **Orders**: Open (status, Cancel per order, Cancel all) and Done today (filled with fill price and partial fills, cancelled, inactive).
- **Fills**: today's fills (reloaded from IB after a restart), with New York time, symbol, side, quantity, price and **P/L** (realized on closing fills, net of commission).
- **Tape** (time and sales for the active symbol, tick by tick), **Depth** (market depth bars).
- **Log**: the audit log (see [Audit log](#audit-log)).
- Footer: Flatten and Close all, with a protection summary.

---

## Price alerts

Set from the Alerts tab or the chart bell. Checked once a second on the server against live quotes. Each alert fires once and stays as fired until removed, unless it repeats.

| Kind | Fires when |
|---|---|
| Above / Below | Last crosses a level |
| ORH 1 / ORH 5 | Last trades over the 1 or 5 min opening range high |
| % change up / down | Change today reaches ±value % |
| RVOL | Relative volume reaches the value |
| Time | A New York time of day, on NYSE trading days |

- **Repeat**: re-arms once its condition clears (a time alert fires once a day).
- **Actions**: an alert can buy (ORH 1/5 at 1R or ½R, 1R or ½R with a low-of-day, midpoint or 3-day-low stop), run a custom button, cancel unfilled entries, or send a position check. Trading actions **ask first** by default: a card with Send / Drop waits 2 minutes, and Telegram says so. On live, an entry from an alert always needs that OK. An action runs only in the mode the alert was set in.
- **Presets**: cancel unfilled entries at 10:30; position check at 15:45.
- EP gappers can get a 5 min ORH alert automatically (Alerts tab toggle).
- A chime plays on the page when an alert fires (Sound toggle).
- Alert symbols get live quotes even when they are on no list.

---

## Telegram

Messages go to one chat (`DESK_TELEGRAM_TOKEN`, `DESK_TELEGRAM_CHAT`), queued off the order path. Each category can be switched off in the Alerts tab:

| Category | Sends |
|---|---|
| Fills | Every fill |
| Stop hits | A protective stop filled |
| Order rejections | IB rejected an order, in plain words plus IB's text |
| Price alerts | Alert fired, and the ask-first prompt for alert actions |
| Stop missing or too large | A position held 30 s with no working stop, or with stops that cover only part of it. After a reconnect: stops that would sell more shares than are held, and what the desk did about it |
| Gateway drops and connects | A drop that outlasts a normal reconnect (150 s), once per outage with a reminder every 3 h, naming a logged-out Gateway and its fix; the recovery, refused reconnects, failed connects, the live 2FA prompt |
| Stale feed / IB not answering | Entries blocked for 30 s by the watchdog, and the recovery |
| Kill switch | Entries locked for the day |

The server watchdog's "desk not answering" and "Gateway failed to start" messages always go out. Live messages start `LIVE ·`.

---

## News

From Massive (`/v2/reference/news`, `MASSIVE_API_KEY`). A year of history is fetched once, then newer stories every 2 minutes for the active symbol.

- One marker per bar, sized by story count and coloured by Massive's own sentiment for the ticker: green positive, red negative, grey neutral, amber mixed, blue unscored.
- Hover a marker for headlines and Massive's reasoning. Click to open them in the News tab (filters, search, links, jump to the bar).
- Per-chart News chip: all, positive, negative, hidden. Markers start hidden; N toggles them.
- Earnings are not shown: Massive's earnings data is not on the plan, and the desk does not guess dates.

---

## EP gappers

When `DESK_EP_URL` points at the EP Desk scanner on the same server, names the scanner passes are added to the EP gappers list as they appear. Each name is added at most once per New York day, so a cleared list stays clear. **Refresh** asks EP Desk to rescan. Float, short interest and sector for the watchlist columns also come from EP Desk, fetched once a day per symbol.

---

## Watchdog and health

**On the desk (Paper and Live)**

- IB is asked the time every second. Three missed beats block new entries.
- **Quote checks before every entry**, per symbol:
  - delayed or frozen data blocks entries at any hour;
  - between 4:00 and 20:00 New York, a quote older than **Max quote age** (default 15 s) blocks entries, and so does a symbol with no quote.
- A red banner names the problem. Sells, stops and cancels always go out.
- A quote stream with no price for 30 s in the regular session is reopened (IB never resends a stream it refused).
- The status bar shows IB round trip, quote age and order acknowledgement time (last and median of 50).

**On the server** (`desk-watch.timer`, every 2 minutes): Telegram if the desk stops answering (after asking again 30 s later, so a deploy is not an alarm), or if a Gateway unit gave up after repeated failed starts.

---

## Kill switches

| Switch | Effect | Exits |
|---|---|---|
| **Daily loss limit** (Settings: max loss in R, max losing trades; 0 = off) | Once hit, anything that buys is refused until the next New York day, even if the day recovers. Kept per mode across restarts. Core holdings are left out of the day's R. Header pill and reason. Trips only on a settled book (every position priced). Buys still working are cancelled when it trips | Always work |
| **Cancel all orders except stops** (hotkey) | Cancels every buy and sell limit on every symbol | Stops stay |
| **Close all** (button or Ctrl+Q, then type `Close all`) | Cancels every order and sells every position at market | — |

---

## Reconnect report

The desk saves a snapshot of positions and open orders every 5 seconds. After a Gateway drop or a desk restart, it compares the snapshot with what IB reports and lists every difference: positions that changed, orders filled or cancelled while away, orders placed outside the desk. The list stays until dismissed, and each line is in the Log.

**Share count lines.** When IB's share count and the desk's do not match, a line shows both numbers and orders for that symbol wait. It goes away by itself once they match. Only when IB's list leaves out a holding or an order does the line carry a button, **IBKR is right about …**: look in TWS or IBKR Mobile first, then confirm a second time. It cancels nothing. **Got it** does not clear these lines, nor the red **URGENT** line about shares that may have no stop.

**Stops larger than the position.** After every connect, reconnect and restored link, the desk also asks IB for the full list of positions and open orders and compares each symbol's stops with the shares held. A stop that would sell more than you hold is shown at the top of the report and sent to Telegram. When it is safe the desk cuts the stop to fit; otherwise it only tells you. The rules are in `ORDER_SAFETY.md`.

---

## Audit log

Every request, refusal, send, IB status change, fill, rejection, realized P&L, trail move, settings change, connect and drop goes into the `audit` table of the desk database.

- **Log tab**: live, with filters and search. **Export CSV** (`/api/audit.csv`, `?day=YYYY-MM-DD` for one day).
- **Timing on every sent order**: key-press time (page clock), desk receive time, send-to-IB time, the page-to-desk gap and the desk's own processing time. Status lines carry IB's acknowledgement time; fills carry the time since the order went to IB.
- **Entry plans** (paper and live): each buy sent also logs its plan: the action, shares, planned entry, stop, dollar risk, 1R at that moment, and the shares already held. `GET /api/plans?since=YYYY-MM-DD&mode=live` returns them with their fills. Each fill has IB's execution id, so a trade journal can match them to IB's own reports. The plan is the one at send; moving the entry or stop later does not change it.
- Logging never waits on the disk: an entry is appended in memory and a writer thread stores it within a quarter second.

---

## Settings

| Setting | Default | Notes |
|---|---|---|
| Trading capital | 0 (= balance) | Per mode |
| Trading capital = cash balance | Off | Per mode. On: capital follows cash |
| Risk % | 0.25 live | Per mode. 1R = capital × % |
| Max position % | 25 | Per mode. 100 = no cap |
| ORH stop | Low of day | Low of day, midpoint, 3-day low or % of price |
| Armed: widest stop | 5% | An armed entry is skipped when its stop is further under the trigger. 0 = no limit |
| Armed: cancel if unfilled at | 10:30 | New York time. Empty = never |
| Armed: cancel when the range low breaks first | On | Checked once a second on the last price |
| Max shares | 10,000 paper / 2,000 live | Per buy order, per mode |
| Max order value | $50,000 paper / $5,000 live | Per buy order, per mode |
| Max quote age | 15 s | Older quotes block entries, 4:00–20:00 |
| Double-press window | 2 s | Same buy again this soon is refused. 0 = off |
| Max daily loss | 3 R | Kill switch, per mode. 0 = off |
| Max losing trades | 0 (off) | Kill switch, per mode |
| Confirm before sending | Off | Live buys always confirm |
| Stops trigger | Extended hours too | Or regular hours only |
| Hotkeys | DAS layout | See [HOTKEYS.md](HOTKEYS.md) |

Settings are saved on the server, so they follow you to any browser. Settings shows the live balance and the resulting 1R as you type. While connected to Live, the sizing and loss fields are the live account's own.

---

## Phone and iPhone

Under 800 px wide (or 500 px tall sideways) the desk switches to a phone layout: slim top bar (mode, symbol, price, change, status, settings), one full-screen tab at a time, and a bottom tab bar (chart, trade, book, lists).

- **Status line** under the app bar: mode, Orders on / off (or "Approve IB login in IBKR Mobile" while a live login waits), quote age or the reason entries are blocked, and the market session. Tap it for the full status text.
- **App bar** stays one row when connected: Settings and Disconnect sit in the `⋯` menu (Disconnect explains itself, and asks twice, while a live login is pending). The connection dot moves into the status line.
- **Chart chips** above the chart pick one chart at a time. Each names its symbol and timeframe (`LMT 5m`); a chart pinned to another symbol carries a pin icon (`SPY D`). The timeframe itself changes in the chart's own header.
- **Account summary** at the top of the Book tab: net liq, day P&L and R, unrealized, realized, buying power, cash.
- Dialogs (Settings, hotkeys, Close all) keep their title bar and buttons on screen; only the middle scrolls.
- Book tables scroll sideways with the symbol column pinned.
- Close all needs the typed confirm on the phone too.
- Inputs are 16 px so iOS does not zoom; safe-area insets for the notch and home bar.
- **iPhone home-screen app**: add the page to the home screen; it runs full screen with an opaque status bar.
- The desk is reached over Tailscale only.

---

## Session clock and market calendar

The status bar shows the New York session (pre-market, regular, post-market, closed) and a countdown to the next phase. NYSE holidays and 1 pm early closes are built in by rule (observed dates, Good Friday, Juneteenth), checked against the published 2025 and 2026 schedules. Days in trade, the regular-session and pre-market checks, ORH alert ranges and time alerts all skip holidays.
