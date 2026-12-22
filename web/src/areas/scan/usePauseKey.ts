import { useEffect, useEffectEvent } from "react";

const BUTTON = "button, a, summary, [role=button]";

/**
 * Space pauses while the camera runs, also after a button was pressed with the mouse or a finger and still has the
 * focus. Only somebody who went to the button with Tab presses the button with it.
 */
export function usePauseKey(pause: (() => void) | undefined): void {
  const press = useEffectEvent((event: KeyboardEvent, byTab: boolean) => {
    if (!pause || byTab || event.key !== " " || event.repeat || event.ctrlKey || event.metaKey || event.altKey) return;
    const button = event.target instanceof Element ? event.target.closest<HTMLElement>(BUTTON) : null;
    if (!button || document.querySelector(".dialog, .menu, .waiting")) return; // elsewhere the keys of the page do it
    event.preventDefault();
    button.blur(); // or the browser presses it when the key goes up
    pause();
  });
  useEffect(() => {
    let byTab = false;
    const key = (event: KeyboardEvent) => {
      if (event.key === "Tab") byTab = true;
      press(event, byTab);
    };
    const pointer = () => {
      byTab = false;
    };
    window.addEventListener("keydown", key, true);
    window.addEventListener("pointerdown", pointer, true);
    return () => {
      window.removeEventListener("keydown", key, true);
      window.removeEventListener("pointerdown", pointer, true);
    };
  }, []);
}
