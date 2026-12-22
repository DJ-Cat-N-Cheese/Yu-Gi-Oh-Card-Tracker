import { type RefObject, useEffect } from "react";

const STOPS = "a[href], button, input, select, textarea, [tabindex]";

/**
 * Tab goes round inside an open window. The library puts an invisible stop before and after the window and moves the
 * focus on from there, but only with the next frame: a second Tab within that frame gets out into the page below.
 * Here the focus moves on at once, and the library does not hear of it, or it would move it a second time.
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
