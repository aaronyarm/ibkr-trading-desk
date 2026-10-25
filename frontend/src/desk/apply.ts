import type { DeskState, LastBar, Pane, Tick, BookMessage } from "./types";

function mergeBars(panes: Pane[], updates: LastBar[]): Pane[] {
  if (updates.length === 0) return panes;
  return panes.map((pane) => {
    const update = updates.find((item) => item.paneId === pane.id);
    // A bar for another symbol (a switch in flight) never lands on this chart.
    if (!update || pane.bars.length === 0 || update.symbol !== pane.symbol) return pane;
    const last = pane.bars[pane.bars.length - 1];
    if (update.bar.time < last.time) return pane;
    const bars = pane.bars.slice();
    if (last.time === update.bar.time) bars[bars.length - 1] = update.bar;
    else bars.push(update.bar);
    return { ...pane, bars };
  });
}

export function applyTick(state: DeskState, tick: Tick): DeskState {
  return {
    ...state,
    quotes: tick.quotes,
    positions: tick.positions,
    account: tick.account,
    portfolio: tick.portfolio ?? state.portfolio,
    tape: tick.tape,
    depth: tick.depth,
    panes: mergeBars(state.panes, tick.bars),
  };
}

export function applyBook(state: DeskState, book: BookMessage): DeskState {
  const { bars, type: _type, ...rest } = book;
  return { ...state, ...rest, panes: mergeBars(state.panes, bars ?? []) };
}
