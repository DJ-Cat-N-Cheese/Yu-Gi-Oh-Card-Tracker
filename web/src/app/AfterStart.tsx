import { useEffect } from "react";
import { useLocation } from "react-router";

import { undoLast } from "../data/lastUndo";
import { rememberCard } from "../data/recent";
import { useGuestAtLogo } from "../ui/guest/useGuest";
import { HistoryWarning } from "./HistoryWarning";

/** What the frame does besides, and nobody waits for: not in the first load. */
export function AfterStart() {
  const { pathname } = useLocation();
  useEffect(() => {
    const card = /^\/cards\/(\d+)$/.exec(pathname);
    if (card) rememberCard(Number(card[1]));
  }, [pathname]);
  useUndoKey();
  useGuestAtLogo();
  return <HistoryWarning />;
}

/** Ctrl+Z takes back the last saved change. In a field and in a window it belongs to the text there. */
function useUndoKey(): void {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() !== "z" || !(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey || event.repeat) return;
      if (event.target instanceof Element && event.target.closest("input:not([type=radio], [type=checkbox]), textarea, select, [contenteditable], [role=dialog]")) return;
      undoLast();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}
