type Press = "click" | "contextmenu";
interface Row {
  type: Press;
  /** What was under the mouse at the first press. */
  what: unknown;
  whatIs: (target: Element) => unknown;
  x: number;
  y: number;
  /** It has gone, so nothing counts here any more. */
  isGone: boolean;
  ends: number;
}

/** After something has gone, its place takes nothing until so long after the last press, or until the mouse has moved. */
const PAUSE_MS = 1000;
/** So long an open row waits for the next press. */
const WAIT_MS = 10_000;
const LOOK_MS = 150;

let row: Row | undefined;
let look: ReturnType<typeof setInterval> | undefined;

const isNear = ({ clientX, clientY }: MouseEvent, { x, y }: Row) => Math.hypot(clientX - x, clientY - y) <= (window.matchMedia("(hover: none)").matches ? 24 : 4);

function end(): void {
  row = undefined;
  clearInterval(look);
  window.removeEventListener("click", press, true);
  window.removeEventListener("contextmenu", press, true);
  window.removeEventListener("pointermove", move, true);
}

function gone(now: Row): void {
  now.isGone = true;
  now.ends = Date.now() + PAUSE_MS;
}

function check(): void {
  if (!row) return;
  const there = document.elementFromPoint(row.x, row.y);
  if (!row.isGone && (!there || row.whatIs(there) !== row.what)) gone(row);
  if (Date.now() > row.ends) end();
}

function move(event: PointerEvent): void {
  if (row && event.pointerType === "mouse" && !isNear(event, row)) end();
}

function press(event: MouseEvent): void {
  if (!row || event.type !== row.type || (event.type === "click" && event.detail === 0)) return; // 0: with the keyboard
  if (!isNear(event, row) || Date.now() > row.ends) return end();
  if (event.target instanceof Element && row.whatIs(event.target) === row.what) {
    row.isGone = false;
    row.ends = Date.now() + WAIT_MS;
    return;
  }
  gone(row);
  event.preventDefault();
  event.stopImmediatePropagation();
}

/**
 * Fast presses at one place all mean what was there at the first one. When its last copy goes, the next card moves under
 * the mouse, and would lose a copy too. To be called with every press that takes something away; the presses that reach
 * something else then do nothing. `whatIs` says what a part of the page belongs to, only from what stands in the page.
 */
export function pressedHere(event: MouseEvent, whatIs: (target: Element) => unknown): void {
  if (!(event.target instanceof Element) || (event.type === "click" && event.detail === 0)) return;
  end();
  row = { type: event.type as Press, what: whatIs(event.target), whatIs, x: event.clientX, y: event.clientY, isGone: false, ends: Date.now() + WAIT_MS };
  look = setInterval(check, LOOK_MS);
  window.addEventListener("click", press, true);
  window.addEventListener("contextmenu", press, true);
  window.addEventListener("pointermove", move, true);
}
