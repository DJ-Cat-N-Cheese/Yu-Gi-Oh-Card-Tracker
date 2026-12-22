import { type RefObject, useEffect } from "react";

const STOPS = "a[href], button, input, select, textarea, [tabindex]";

/**
 * Tab goes round inside an open window. The library puts an invisible stop before and after the window and moves the
 * focus on from there, but only with the next frame: a second Tab within that frame gets out into the page below.
 * Here the focus moves on at once, and the library does not hear of it, or it would move it a second time.
 *
 * Works around @base-ui/react 1.9.0: `FloatingFocusManager` moves the focus from its `FocusGuard` with `enqueueFocus`,
 * which waits for `requestAnimationFrame`. Remove this file once it calls `focus()` at once; the first test in
 * e2e/app/overlays.spec.ts then passes without it.
 */
export function useKeepFocus(popup: RefObject<HTMLElement | null>): void {
  useEffect(() => {
    const onFocus = (event: FocusEvent) => {
      const window = popup.current;
      const before = event.target === window?.previousElementSibling;
      if (!window || (!before && event.target !== window.nextElementSibling)) return;
      const stops = [...window.querySelectorAll<HTMLElement>(STOPS)].filter(
        (element) => element.tabIndex >= 0 && !element.matches(":disabled") && element.getClientRects().length > 0,
      );
      event.stopImmediatePropagation();
      (stops.at(before ? -1 : 0) ?? window).focus();
    };
    document.addEventListener("focusin", onFocus, true);
    return () => document.removeEventListener("focusin", onFocus, true);
  }, [popup]);
}

/**
 * What has the focus may go, e.g. with the item it belongs to. Then the window gets the focus, so that the next Tab
 * does not start in the page below. The library does the same, but only when `focusout` tells it; Safari sends none for
 * what is taken out of the page.
 */
export function catchFocus(popup: HTMLElement): void {
  let last: EventTarget | null = null;
  popup.addEventListener("focusin", ({ target }) => {
    last = target;
  });
  new MutationObserver(() => {
    if (last instanceof Node && !popup.contains(last) && document.activeElement === document.body) popup.focus();
  }).observe(popup, { childList: true, subtree: true });
}

/**
 * The window never takes the focus from something inside it. When the field with the focus goes, e.g. with the item it
 * belongs to, the library gives the focus to the window, and once more with the next frame. Whoever was typing in
 * another field by then lost the text.
 *
 * Works around @base-ui/react 1.9.0: `restoreFocusFrame` in `FloatingFocusManager`, with `restoreFocus: "popup"`.
 * Remove it once the library looks where the focus is first; "what is typed right after Add another item stays" in
 * e2e/money/money.spec.ts then passes without it.
 */
export function yieldFocus(popup: HTMLElement): void {
  popup.focus = (options) => {
    const now = document.activeElement;
    if (now === popup || !popup.contains(now)) HTMLElement.prototype.focus.call(popup, options);
  };
}
