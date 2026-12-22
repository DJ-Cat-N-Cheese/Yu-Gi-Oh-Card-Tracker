import { type ReactNode, useEffect, useEffectEvent, useRef } from "react";

const TEXT = "input:not([type=checkbox]), textarea, select, [contenteditable]";
/** Presses that follow each other faster than this belong together. */
const SERIES_MS = 500;

interface RightClickProps {
  /** Does it, and says whether there was something to do it with. */
  run: (target: Element) => boolean;
  className?: string;
  children: ReactNode;
}

/**
 * Around cards: the right button of the mouse does something with the one under it. Where there is none, in a text field,
 * for the menu key and for a finger that is held, the browser shows its own menu. An extra: the page must offer the same
 * with buttons.
 */
export function RightClick({ run, className, children }: RightClickProps) {
  const place = useRef<HTMLDivElement>(null);
  const last = useRef(-SERIES_MS);
  const latest = useEffectEvent((event: MouseEvent, target: Element) => {
    const isSeries = event.timeStamp - last.current < SERIES_MS;
    // Fast presses go on where the last copy has just gone; the browser's menu would be in the way there.
    if (run(target) || isSeries || target.closest(".kept-place")) {
      event.preventDefault();
      last.current = event.timeStamp;
    }
  });
  useEffect(() => {
    const element = place.current!;
    let byMouse = false;
    let pressed: EventTarget | null = null;
    const down = ({ pointerType, target }: PointerEvent) => {
      byMouse = pointerType === "mouse";
      pressed = target;
    };
    const key = () => { byMouse = false; };
    const menu = (event: MouseEvent) => {
      // What was under the mouse when the button went down; some systems report this only when it comes up.
      if (byMouse && pressed instanceof Element && !pressed.closest(TEXT)) latest(event, pressed);
    };
    element.addEventListener("pointerdown", down, true);
    element.addEventListener("keydown", key, true);
    element.addEventListener("contextmenu", menu);
    return () => {
      element.removeEventListener("pointerdown", down, true);
      element.removeEventListener("keydown", key, true);
      element.removeEventListener("contextmenu", menu);
    };
  }, []);
  return <div ref={place} className={className}>{children}</div>;
}
