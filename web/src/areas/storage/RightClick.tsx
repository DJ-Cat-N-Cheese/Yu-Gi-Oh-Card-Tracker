import { type ReactNode, useEffect, useEffectEvent, useRef } from "react";

const TEXT = "input:not([type=checkbox]), textarea, select, [contenteditable]";

/**
 * Around cards: the right button of the mouse does something with the one under it. `run` says whether there was one;
 * otherwise, in a text field, for the menu key and for a finger that is held, the browser shows its own menu. An
 * extra: the page must offer the same with buttons.
 */
export function RightClick({ run, children }: { run: (target: Element) => boolean; children: ReactNode }) {
  const place = useRef<HTMLDivElement>(null);
  const latest = useEffectEvent(run);
  useEffect(() => {
    const element = place.current!;
    let byMouse = false;
    const down = ({ pointerType }: PointerEvent) => { byMouse = pointerType === "mouse"; };
    const key = () => { byMouse = false; };
    const menu = (event: MouseEvent) => {
      if (byMouse && event.target instanceof Element && !event.target.closest(TEXT) && latest(event.target)) event.preventDefault();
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
  return <div ref={place} className="storage-cards">{children}</div>;
}
