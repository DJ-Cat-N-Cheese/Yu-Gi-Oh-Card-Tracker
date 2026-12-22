import { useEffect, useEffectEvent } from "react";

const TYPING = "input:not([type=radio], [type=checkbox]), textarea, select, [contenteditable]";
const COVERED = ".dialog, .menu, .waiting";

/**
 * Single keys of a page, as its buttons show them: `useKeys({ f: oneMore, " ": pause })`. Not while somebody types, in
 * a window or a menu, or together with Ctrl, Alt or Cmd. Space and Enter stay with the button that has the focus.
 */
export function useKeys(keys: Record<string, (() => void) | undefined>): void {
  const press = useEffectEvent((event: KeyboardEvent) => {
    const act = keys[event.key.length === 1 ? event.key.toLowerCase() : event.key];
    if (!act || event.repeat || event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
    const target = event.target instanceof Element ? event.target : document.body;
    if (target.closest(TYPING) || document.querySelector(COVERED)) return;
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
