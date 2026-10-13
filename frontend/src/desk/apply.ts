import type { DeskState, Tick } from "./types";

export function applyTick(state: DeskState, tick: Tick): DeskState {
  return {
    ...state,
    quotes: tick.quotes,
    positions: tick.positions,
    account: tick.account,
    tape: tick.tape,
    depth: tick.depth,
    panes: state.panes.map((pane) => {
      const update = tick.bars.find((bar) => bar.paneId === pane.id);
      if (!update || pane.bars.length === 0) return pane;
      const bars = pane.bars.slice();
      const last = bars[bars.length - 1];
      if (last.time === update.bar.time) bars[bars.length - 1] = update.bar;
      else bars.push(update.bar);
      return { ...pane, bars };
    }),
  };
}

export function applyBook(state: DeskState, book: DeskState): DeskState {
  return { ...state, ...book, panes: state.panes };
}
