import { useEffect, useEffectEvent } from "react";

const TYPING = "input:not([type=radio], [type=checkbox]), textarea, select, [contenteditable]";
/** `data-decision`: a question whose answer is on its way takes no second press. */
const COVERED = ".menu, .waiting, [data-decision][inert]";

/**
 * Single keys of a page, as its buttons show them: `useKeys({ f: oneMore, " ": pause })`. Not while somebody types, in
 * a window or a menu, or together with Ctrl, Alt or Cmd. Space and Enter stay with the button that has the focus.
 * `inWindow`: these are the keys of a window; they rest while another one is open over it.
 */
export function useKeys(keys: Record<string, (() => void) | undefined>, inWindow = false): void {
  const press = useEffectEvent((event: KeyboardEvent) => {
    const act = keys[event.key.length === 1 ? event.key.toLowerCase() : event.key];
    if (!act || event.repeat || event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
    const target = event.target instanceof Element ? event.target : document.body;
    if (target.closest(TYPING) || document.querySelector(COVERED) || document.querySelectorAll(".dialog").length > (inWindow ? 1 : 0)) return;
    if ((event.key === " " || event.key === "Enter") && target.closest("button, a, summary, [role=button], input")) return;
    event.preventDefault();
    act();
  });
  useEffect(() => {
    const listener = (event: KeyboardEvent) => press(event);
    window.addEventListener("keydown", listener);
    return () => window.removeEventListener("keydown", listener);
  }, []);
}
