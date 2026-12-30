import { onOwnAnswer } from "../api/client";
import { whenDrawn } from "../ui/whenDrawn";
import { queryClient } from "./queryClient";

/**
 * Whose a change on the page is. The news of the server do not say it, so the page goes by what it knows itself: what it
 * has sent, and whether anything has arrived since the person last pressed or typed. In doubt it
 * is another's.
 */
let arrived = 0;
queryClient.getQueryCache().subscribe((event) => {
  if (event.type === "updated" && event.action.type === "success") arrived++;
});

/**
 * So long after a press or key a change can be what the person did to the page itself, e.g. a filter taken off. The time
 * counts from the first picture drawn after it: a slow device takes long to draw what was asked for.
 */
const ACTED_MS = 500;
let acted: { drawn: number | undefined; arrived: number } = { drawn: -Infinity, arrived: 0 };
const act = (event: Event): void => {
  if (!event.isTrusted) return;
  const now: typeof acted = { drawn: undefined, arrived };
  acted = now;
  whenDrawn(() => (now.drawn = performance.now()));
};
if (typeof window !== "undefined") for (const name of ["click", "keydown"]) window.addEventListener(name, act, true);

/** A change on the page now is the person's own: they have just acted, and nothing has arrived from anywhere since. */
export const isOwnDoing = (): boolean => arrived === acted.arrived && (acted.drawn === undefined || performance.now() - acted.drawn < ACTED_MS);

/** What is loaded for an own change is waited for this long at most. */
const LOAD_MS = 5000;
const DRAWN_MS = 50;
let shown = 0;
const watchers = new Set<() => void>();
onOwnAnswer(() => {
  const since = performance.now();
  // First the change puts its answer in or asks for what it changed; then that has to arrive.
  const look = () => {
    if (queryClient.isFetching() > 0 && performance.now() - since < LOAD_MS) return void setTimeout(look, 30);
    // What has arrived is drawn a moment later.
    setTimeout(() => {
      shown++;
      watchers.forEach((watcher) => watcher());
    }, DRAWN_MS);
  };
  setTimeout(look, 0);
});

/** Counts the own changes whose outcome the page shows by now. */
export const ownShown = (): number => shown;
export const watchOwnShown = (watcher: () => void): (() => void) => {
  watchers.add(watcher);
  return () => void watchers.delete(watcher);
};
