import { Tooltip } from "@base-ui/react/tooltip";
import { useEffect, useState } from "react";

const WAIT_MS = 400;
const HOLD_MS = 450; // of a finger, as in `useHold`
const MOVED_PX = 8;

/**
 * One tooltip for every element with `data-tip`: after 400 ms under the mouse, at once for the keyboard, and while a
 * finger is held on it. It then stays until the next touch, and the click that ends the hold does nothing.
 */
export function Tips() {
  const [at, setAt] = useState<{ element: HTMLElement; text: string } | null>(null);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const targetOf = (event: Event) => (event.target instanceof Element ? event.target.closest<HTMLElement>("[data-tip]") : null);
    /** A card with a summary needs the words only for a finger. */
    const wordsOf = (event: Event) => {
      const element = targetOf(event);
      return element?.matches(".summaries [data-card]") ? null : element;
    };
    const show = (element: HTMLElement) => element.isConnected && setAt({ element, text: element.dataset.tip ?? "" });
    let held = false;
    let start: { x: number; y: number } | undefined; // of a finger that may be going to hold
    const hide = () => {
      clearTimeout(timer);
      setAt(null);
    };
    const down = (event: PointerEvent) => {
      hide();
      held = false;
      start = undefined;
      const element = targetOf(event);
      if (event.pointerType === "mouse" || !element || element.closest("[data-holds]")) return;
      start = { x: event.clientX, y: event.clientY };
      timer = setTimeout(() => {
        held = true;
        show(element);
      }, HOLD_MS);
    };
    const move = (event: PointerEvent) => {
      if (start && !held && Math.hypot(event.clientX - start.x, event.clientY - start.y) > MOVED_PX) clearTimeout(timer);
    };
    const up = (event: PointerEvent) => {
      if (event.pointerType !== "mouse" && !held) clearTimeout(timer);
    };
    const click = (event: MouseEvent) => {
      if (!held || event.detail === 0) return;
      held = false;
      event.preventDefault();
      event.stopPropagation();
    };
    const menu = (event: MouseEvent) => {
      if (start && targetOf(event)) event.preventDefault(); // the phone's own menu for a held link
    };
    const over = (event: PointerEvent) => {
      const element = wordsOf(event);
      if (event.pointerType !== "mouse" || (element && event.relatedTarget instanceof Node && element.contains(event.relatedTarget))) return;
      hide();
      if (element) timer = setTimeout(() => show(element), WAIT_MS);
    };
    const focus = (event: FocusEvent) => {
      const element = wordsOf(event);
      if (element && event.target instanceof Element && event.target.matches(":focus-visible")) show(element); // of a tile, the link has the focus
    };
    const key = (event: KeyboardEvent) => event.key === "Escape" && hide();
    document.addEventListener("pointerover", over);
    document.addEventListener("pointerdown", down);
    document.addEventListener("pointermove", move);
    document.addEventListener("pointerup", up);
    document.addEventListener("pointercancel", up);
    document.addEventListener("click", click, true);
    document.addEventListener("contextmenu", menu);
    document.addEventListener("focusin", focus);
    document.addEventListener("focusout", hide);
    document.addEventListener("keydown", key);
    return () => {
      hide();
      document.removeEventListener("pointerover", over);
      document.removeEventListener("pointerdown", down);
      document.removeEventListener("pointermove", move);
      document.removeEventListener("pointerup", up);
      document.removeEventListener("pointercancel", up);
      document.removeEventListener("click", click, true);
      document.removeEventListener("contextmenu", menu);
      document.removeEventListener("focusin", focus);
      document.removeEventListener("focusout", hide);
      document.removeEventListener("keydown", key);
    };
  }, []);

  return (
    <Tooltip.Root open={at !== null}>
      <Tooltip.Portal>
        <Tooltip.Positioner anchor={at?.element ?? null} sideOffset={6} collisionPadding={8} className="popup-place tip-place">
          {/* The element has its own accessible name, so the tooltip is only for the eyes. */}
          <Tooltip.Popup className="tip" aria-hidden="true">
            {at?.text}
          </Tooltip.Popup>
        </Tooltip.Positioner>
      </Tooltip.Portal>
    </Tooltip.Root>
  );
}
