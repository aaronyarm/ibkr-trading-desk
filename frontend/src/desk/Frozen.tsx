import { memo, type ReactNode } from "react";

/**
 * Skips re-rendering a part of the desk while it is hidden (a phone tab not on screen). Its data keeps
 * arriving; the part catches up in one render the moment it shows again. The children are a function so
 * a paused part does not even build its elements.
 */
export const Frozen = memo(
  function Frozen(props: { paused: boolean; children: () => ReactNode }) {
    return <>{props.children()}</>;
  },
  (before, after) => before.paused && after.paused,
);
