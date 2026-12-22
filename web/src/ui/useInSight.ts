import { type RefObject, useEffect } from "react";

/**
 * Brings an answer of the server into sight, with its buttons, and clear of the bar at the end of a window (that bar is
 * in the `scroll-padding` of `.dialog`). Again for every new `reason`, so that a second refusal is seen too.
 * `focus`: somebody has to decide now, so the keyboard and a screen reader go there. The element needs `tabIndex={-1}`;
 * no button is focused, because Enter pressed once more would then decide.
 */
export function useInSight(place: RefObject<HTMLElement | null>, reason: unknown, { focus = false, only }: { focus?: boolean; only?: string } = {}): void {
  useEffect(() => {
    const element = place.current;
    if (reason === undefined || !element || (only && !element.closest(only))) return;
    if (focus) element.focus({ preventScroll: true });
    element.scrollIntoView({ block: "nearest" });
    [...element.querySelectorAll("button, a")].at(-1)?.scrollIntoView({ block: "nearest" }); // if it is higher than the window
  }, [place, reason, focus, only]);
}
