// Crosshair sync between charts, outside React so mouse moves never re-render the desk.

export type CrossEvent =
  | { from: string; time: number; price: number; daily: boolean }
  | { from: string; time: null; price: null; daily: boolean };
type Listener = (event: CrossEvent) => void;

const listeners = new Set<Listener>();

export function onCross(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function publishCross(event: CrossEvent): void {
  for (const listener of listeners) listener(event);
}
