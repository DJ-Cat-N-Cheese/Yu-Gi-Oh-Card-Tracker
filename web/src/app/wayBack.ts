import { useLayoutEffect } from "react";
import { type NavigateFunction, useLocation, useNavigate, useNavigationType } from "react-router";

import { pageTitleNow, usePageTitle } from "../ui/pageTitle";
import type { Here } from "./nav";

interface Seen {
  /** Of this step in the history. */
  key: string;
  path: string;
  /** With what stands behind the `?`. */
  to: string;
  title: string;
  /** It was opened with something behind the `?`, for example for the cards of one set. */
  asked: boolean;
}

/** The pages of this tab by their place in the browser's history, the first one 0. They outlast a reload, as the history does. */
const KEPT = "openyugi-way";
let seen: (Seen | null)[] = read();

function read(): (Seen | null)[] {
  try {
    const kept: unknown = JSON.parse(sessionStorage.getItem(KEPT) ?? "[]");
    return Array.isArray(kept) ? (kept as (Seen | null)[]) : [];
  } catch {
    return [];
  }
}

function keep(next: (Seen | null)[]): void {
  seen = next;
  try {
    sessionStorage.setItem(KEPT, JSON.stringify(seen));
  } catch {
    // No room, or not allowed: after a reload the way back leads to the list the page belongs to.
  }
}

let lastPlace = 0;
/**
 * The place of the page that is shown, or undefined while the browser stands on another one: for a moment after a back
 * that only closed a window, and while the page before is still loading.
 */
function placeOf(key: string): number | undefined {
  const state = window.history.state as { idx?: number; key?: string } | null;
  return (state?.key ?? "default") === key ? (state?.idx ?? 0) : undefined;
}

export interface WayBack {
  /** What that page is called. */
  title: string;
  to: string;
  go: () => void;
}

/** So many steps back, or undefined if the page before is not known. Steps within the same page do not count. */
export function stepsBack(pages: readonly (Seen | null | undefined)[], at: number, path: string): number | undefined {
  for (let place = at - 1; place >= 0; place--) {
    const page = pages[place];
    if (!page) return undefined;
    if (page.path !== path) return at - place;
  }
  return undefined;
}

function wayTo(navigate: NavigateFunction, here: Here, path: string, at: number): WayBack | undefined {
  const steps = stepsBack(seen, at, path);
  if (steps !== undefined) {
    const { title, to } = seen[at - steps]!;
    return { title, to, go: () => void navigate(-steps) }; // as the browser's own button, so the page is where it was
  }
  if (here.page!.to === path) return undefined;
  const { label, to } = here.page!;
  return { title: label, to, go: () => void navigate(to, { replace: true }) };
}

/**
 * The page somebody came from, by its name: for a page below one of the menu, such as a card, and for one of the menu
 * that was opened for something, such as "Add or remove" for one set. Without a page before it, for example from a
 * shared link, a page below the menu leads to the list it belongs to.
 */
export function useWayBack(here: Here): WayBack | undefined {
  const { pathname, search, key } = useLocation();
  const type = useNavigationType();
  const navigate = useNavigate();
  usePageTitle(); // a page can learn its name later than it opens
  const place = placeOf(key);
  const at = place ?? lastPlace;
  const known = seen[at]?.path === pathname && (type !== "PUSH" || seen[at].key === key) ? seen[at] : undefined;
  const before = seen[at - 1];
  // A filter that is set later is no such question: then nothing may move.
  const asked = known?.asked ?? (type === "PUSH" && (before?.path === pathname ? before.asked : search !== ""));
  useLayoutEffect(() => {
    if (place === undefined) return;
    lastPlace = place;
    const now = { key, path: pathname, to: pathname + search, title: pageTitleNow() ?? known?.title ?? here.page?.label ?? "", asked };
    if (known && known.key === key && known.to === now.to && known.title === now.title) return;
    const next = type === "PUSH" ? seen.slice(0, at) : [...seen];
    while (next.length < at) next.push(null);
    next[at] = now;
    keep(next);
  });
  return here.page && (here.page.to !== pathname || asked) ? wayTo(navigate, here, pathname, at) : undefined;
}
