import { useRef } from "react";

type Props = {
  // "x" drags left and right (a vertical bar). "y" drags up and down.
  dir: "x" | "y";
  label: string;
  onDrag: (delta: number) => void;
  onReset: () => void;
  className?: string;
};

export function Splitter(props: Props) {
  const last = useRef<number | null>(null);

  function stop(event: React.PointerEvent<HTMLDivElement>) {
    if (last.current == null) return;
    last.current = null;
    event.currentTarget.releasePointerCapture(event.pointerId);
    document.body.classList.remove("resizing", "resizing-x", "resizing-y");
  }

  return (
    <div
      className={`splitter splitter-${props.dir} ${props.className ?? ""}`}
      role="separator"
      aria-orientation={props.dir === "x" ? "vertical" : "horizontal"}
      aria-label={props.label}
      title={`${props.label}. Drag to resize, double-click to reset.`}
      tabIndex={0}
      onPointerDown={(event) => {
        if (event.button !== 0) return;
        event.preventDefault();
        last.current = props.dir === "x" ? event.clientX : event.clientY;
        event.currentTarget.setPointerCapture(event.pointerId);
        // Charts swallow pointer events; this class turns them off while dragging.
        document.body.classList.add("resizing", `resizing-${props.dir}`);
      }}
      onPointerMove={(event) => {
        if (last.current == null) return;
        const now = props.dir === "x" ? event.clientX : event.clientY;
        const delta = now - last.current;
        if (delta) props.onDrag(delta);
        last.current = now;
      }}
      onPointerUp={stop}
      onPointerCancel={stop}
      onDoubleClick={props.onReset}
      onKeyDown={(event) => {
        const step = event.shiftKey ? 64 : 16;
        const back = props.dir === "x" ? "ArrowLeft" : "ArrowUp";
        const forward = props.dir === "x" ? "ArrowRight" : "ArrowDown";
        if (event.key === back) props.onDrag(-step);
        else if (event.key === forward) props.onDrag(step);
        else return;
        event.preventDefault();
        event.stopPropagation();
      }}
    >
      <span className="grip" />
    </div>
  );
}
