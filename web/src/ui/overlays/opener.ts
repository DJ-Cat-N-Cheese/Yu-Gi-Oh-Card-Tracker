/**
 * What opened a dialog, to give the focus back. Safari does not focus a button that is clicked, so the last
 * pressed control counts as well.
 */
const CONTROL = "button, a[href], input, select, textarea, [tabindex]";
const RECENT_MS = 1000;

let pressed: HTMLElement | null = null;
let pressedAt = -Infinity;

document.addEventListener(
  "click",
  (event) => {
    pressed = event.target instanceof Element ? event.target.closest<HTMLElement>(CONTROL) : null;
    pressedAt = event.timeStamp;
  },
  { capture: true },
);

let touched = false;
document.addEventListener("pointerdown", ({ pointerType }) => (touched = pointerType === "touch"), { capture: true });
document.addEventListener("keydown", () => (touched = false), { capture: true });

/** The last press was by finger. The library only knows that of windows with a trigger of its own, and ours have none. */
export const isByTouch = (): boolean => touched;

/** A menu is gone when its entry opens a window; the focus belongs to what opened the menu. */
export function openedFrom(element: HTMLElement): void {
  pressed = element;
  pressedAt = performance.now();
}

export function currentOpener(): HTMLElement | null {
  if (pressed?.isConnected && performance.now() - pressedAt < RECENT_MS) return pressed;
  return document.activeElement instanceof HTMLElement && document.activeElement !== document.body ? document.activeElement : null;
}

/** What was made anew meanwhile still has the same name. */
const sameAs = (opener: HTMLElement | null): HTMLElement | undefined =>
  opener?.ariaLabel && !opener.isConnected ? [...document.querySelectorAll<HTMLElement>(`.dialog ${opener.localName}`)].find((one) => one.ariaLabel === opener.ariaLabel) : undefined;

/** The opener, or the heading of the page if it is gone. */
export function focusAfter(opener: HTMLElement | null): HTMLElement | null {
  return opener?.isConnected && opener.offsetParent !== null ? opener : sameAs(opener) ?? document.querySelector<HTMLElement>("#content h1");
}
