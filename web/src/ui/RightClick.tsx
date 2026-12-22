import { type ReactNode, useEffect, useEffectEvent, useRef } from "react";

import { pressedHere } from "./onePlace";

const TEXT = "input:not([type=checkbox]), textarea, select, [contenteditable]";

interface RightClickProps {
  /** Does it, and says whether there was something to do it with. */
  run: (target: Element) => boolean;
  /** Which card a part of the page belongs to, from what stands in the page: fast presses only count for the first one. */
  whatIs: (target: Element) => string | undefined;
  className?: string;
  children: ReactNode;
}

/**
 * Around cards: the right button of the mouse does something with the one under it. Where there is none, in a text field,
 * for the menu key and for a finger that is held, the browser shows its own menu. An extra: the page must offer the same
 * with buttons.
 */
export function RightClick({ run, whatIs, className, children }: RightClickProps) {
  const place = useRef<HTMLDivElement>(null);
  const latest = useEffectEvent((event: MouseEvent, target: Element) => {
    if (!run(target)) return;
    event.preventDefault();
    pressedHere(event, whatIs);
  });
  useEffect(() => {
    const element = place.current!;
    let byMouse = false;
    const down = ({ pointerType }: PointerEvent) => { byMouse = pointerType === "mouse"; };
    const key = () => { byMouse = false; };
    const menu = (event: MouseEvent) => {
      if (byMouse && event.target instanceof Element && !event.target.closest(TEXT)) latest(event, event.target);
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
