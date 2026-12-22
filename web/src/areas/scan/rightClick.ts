import type { MouseEvent, PointerEvent } from "react";

let last: string | undefined; // what was pressed last; a page has one pointer at a time

/** A right click with the mouse takes one copy out, as in a deck. The menu key and a finger keep what they do; Remove in the menu does the same. */
export const rightClick = (run: () => void) => ({
  onPointerDownCapture: ({ pointerType }: PointerEvent) => { last = pointerType; },
  onContextMenu: (event: MouseEvent) => {
    if (last === "touch" || last === "pen") return event.preventDefault(); // holding selects
    if (event.button !== 2 || (event.target as Element).closest("input, select, textarea")) return;
    event.preventDefault();
    run();
  },
});
