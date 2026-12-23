import type { CSSProperties } from "react";

const WIDTH = 520;
const LEAST = 300;
const GAP = 12;
/** With less height than this below or above a tile, it stands over a part of it, so high that its picture fits. */
const LOW = 160;
const LEAST_HEIGHT = 280;
/** A line as wide as this has no side near the mouse. */
const LINE = 500;

type Box = Pick<DOMRect, "left" | "right" | "top" | "bottom">;

/**
 * Where a summary stands: beside the card, on the side with more room, and from its edge to where the window has more
 * height. For a line, or without room beside: below or above it, and not under the mouse at `x`, so that the next
 * lines can still be reached. Where that leaves too little height, it stands over a part of the card, but never over a
 * part of a line. A press goes through it to the card (`CardSummaries`).
 */
export function placeAt({ left, right, top, bottom }: Box, x?: number): CSSProperties {
  const { clientWidth, clientHeight } = document.documentElement;
  const first = Math.max(0, document.querySelector(".top")?.getBoundingClientRect().bottom ?? 0) + GAP; // the bar above the page stays free
  const after = clientWidth - right >= left;
  const width = Math.min(WIDTH, (after ? clientWidth - right : left) - 2 * GAP);
  const down = top - first < clientHeight - bottom;
  if (right - left < LINE && width >= LEAST) {
    const start = down ? Math.max(first, top) : Math.max(GAP, clientHeight - bottom);
    return { width, maxHeight: clientHeight - start - (down ? GAP : first), ...(after ? { left: right + GAP } : { left: left - GAP - width }), ...(down ? { top: start } : { bottom: start }) };
  }
  const edge = down ? GAP : first;
  const beside = down ? bottom + 2 : clientHeight - top + 2;
  const covers = right - left < 2 * (bottom - top) && clientHeight - beside - edge < LOW;
  const start = covers ? Math.min(beside, (down ? first : GAP) + Math.max(0, clientHeight - first - GAP - LEAST_HEIGHT)) : beside;
  const wide = Math.min(WIDTH, clientWidth - 2 * GAP);
  const from = x === undefined ? left : x + 2 * GAP + wide <= clientWidth - GAP ? x + 2 * GAP : x - 2 * GAP - wide;
  return { width: wide, maxHeight: Math.max(0, clientHeight - start - edge), left: Math.min(Math.max(GAP, from), clientWidth - GAP - wide), ...(down ? { top: start } : { bottom: start }) };
}
