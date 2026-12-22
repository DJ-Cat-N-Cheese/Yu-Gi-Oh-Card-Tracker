import type { MouseEvent } from "react";

/** A press on the logo of Home waits at most this long for the guest, which is loaded after the start. */
export const WAIT_MS = 3000;
let pressed = -Infinity;

/** For the logo while Home is open. Once the guest is there it takes the presses itself, and marks them as handled. */
export function pressEarly(event: MouseEvent): void {
  if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault(); // Home is open already
  pressed = performance.now();
}

/** When the logo was pressed before anybody listened. Said once. */
export function earlyPress(): number {
  const at = pressed;
  pressed = -Infinity;
  return at;
}
