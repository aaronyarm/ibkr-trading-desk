# Hotkeys

The defaults follow the DAS Trader layout the desk was ported from. Every key can be remapped.

## Remapping

Press **?** (or the keyboard icon) to open the editor.

- Click an action, press the new combination, then **Save**.
- **Backspace** clears one key; **↺** puts one back; **Reset all** returns to the DAS layout.
- A key taken from another action moves, and the other action is left unassigned.
- The map is saved with the settings on the server, so it follows you to any browser.
- `Enter`, `Escape` and `/` are kept by the desk (send, drop, symbol search).
- Chrome keeps some combinations in a normal tab (`Ctrl+1`–`Ctrl+9`, `Ctrl+T`, `Ctrl+W`, `F11`, `F12` and a few more). The editor marks them. They work when the desk runs as an app window: `chrome --app=<desk address>`.

Holding a key sends one order, never a repeat. An identical buy pressed again within the double-press window (Settings, default 2 s) is refused.

## Entry

| Action | Default |
|---|---|
| Buy over the 1 min opening range high | F8 |
| Buy over the 5 min opening range high | F9 |
| ½R buy over the 1 min opening range high | — |
| ½R buy over the 5 min opening range high | — |
| 1R buy, stop under the low of day | Ctrl+2 |
| ½R buy, stop under the low of day | Ctrl+3 |
| 1R buy, stop at half the day's range | Ctrl+Y |
| ½R buy, stop at half the day's range | F11 |
| 1R buy, stop under the 3-day low | Alt+4 |
| ½R buy, stop under the 3-day low | Alt+5 |
| Buy $10 risk, $1 stop | Ctrl+P |
| Freeroll add | Ctrl+= |
| Test buy at the open | F10 |
| 1R / ½R buy, stop % of price | none |
| 1R / ½R buy at the open (% of price, 3-day low) | none |

## Stop

| Action | Default |
|---|---|
| Stop under the low of day | Ctrl+7 |
| Stop at half the day's range | Ctrl+X |
| Stop under the 3-day low | Alt+3 |
| Stop to breakeven (your cost) | — |

## Exit

| Action | Default | Notes |
|---|---|---|
| Sell 33% | Ctrl+5 | |
| Sell 50% near the last | Ctrl+6 | |
| Sell 70%, stop the rest at cost | Ctrl+4 | |
| Flatten the symbol | Ctrl+9 | Never waits for confirm |
| Close every position (**Close all**) | Ctrl+Q | Opens a dialog; type `Close all` to send |
| Cancel all orders except stops | — | Never waits for confirm |
| Cancel the symbol's orders | Ctrl+C | Never waits for confirm |

## Chart

These are the only keys a pop-out chart window answers.

| Action | Default |
|---|---|
| 3 min · today | F1 |
| 15 min · today | F2 |
| 1 hour · 15 days | F3 |
| Daily · 1 year | F4 |
| Weekly · 4 years | F5 |
| Monthly · 5 years | F6 |
| 12 hour · 6 months | F7 |
| Reset the chart view | Insert |
| Zoom in / out | Num+ / Num- |
| Line at the crosshair | PageDown |
| Draw a trendline | T |
| News markers on / off | N |

## Desk

| Action | Default |
|---|---|
| Jump to the order panel | End |
| Keyboard and hotkey editor | ? |
| Symbol search | / (fixed) |
| Send / drop the confirm card | Enter / Esc (fixed) |

Custom buttons can each carry their own hotkey too (see [FEATURES.md › Custom buttons](FEATURES.md#custom-buttons)).
