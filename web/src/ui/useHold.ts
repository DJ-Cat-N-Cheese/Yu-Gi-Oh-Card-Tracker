import { type MouseEvent, type PointerEvent, useEffect, useRef } from "react";

const HOLD_MS = 450;
const MOVED_PX = 8;

/**
 * Holding a finger on something opens its menu. The mouse keeps the browser's own menu (open in a new tab). The click that ends the hold does nothing.
 * Never the only way: the same menu has a button on the card's page or in the selection bar.
 */
export function useHold(onHold: ((element: HTMLElement) => void) | undefined) {
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const start = useRef({ x: 0, y: 0 });
  const held = useRef(false);
  const touched = useRef(false);
  const stop = () => clearTimeout(timer.current);
  useEffect(() => () => clearTimeout(timer.current), []);
  if (!onHold) return {};
  return {
    "data-holds": "", // no bubble on hold: this has something better
    onPointerDown: (event: PointerEvent<HTMLElement>) => {
      held.current = false;
      touched.current = event.pointerType !== "mouse";
      if (!touched.current) return;
      const element = event.currentTarget;
      start.current = { x: event.clientX, y: event.clientY };
      stop();
      timer.current = setTimeout(() => {
        held.current = true;
        onHold(element);
      }, HOLD_MS);
    },
    onPointerMove: (event: PointerEvent<HTMLElement>) => {
      if (Math.hypot(event.clientX - start.current.x, event.clientY - start.current.y) > MOVED_PX) stop();
    },
    onPointerUp: stop,
    onPointerCancel: stop,
    onContextMenu: (event: MouseEvent<HTMLElement>) => {
      if (!touched.current) return;
      event.preventDefault(); // Android's own menu for a held link
      stop();
      if (!held.current) onHold(event.currentTarget);
      held.current = true;
    },
    onClickCapture: (event: MouseEvent<HTMLElement>) => {
      if (held.current && event.detail > 0) {
        event.preventDefault();
        event.stopPropagation();
      }
      held.current = false;
    },
  };
}
