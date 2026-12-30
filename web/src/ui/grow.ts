import { note } from "../api/report";

let last: HTMLElement | undefined;

/**
 * While the browser waits for the new page it draws nothing, and gives up only after 4 s; WebKit on Linux did that now
 * and then (#681). After this long the movement is left out and the page is drawn again.
 */
const LIMIT_MS = 1000;
const SLOW_MS = 2000;
const start = typeof document === "undefined" ? undefined : document.startViewTransition?.bind(document);
if (start) {
  document.startViewTransition = (update) => {
    const transition = start(update);
    const began = performance.now();
    let skipped = false;
    const timer = setTimeout(() => {
      skipped = true;
      transition.skipTransition();
    }, LIMIT_MS);
    const done = () => {
      clearTimeout(timer);
      const ms = Math.round(performance.now() - began);
      if (skipped || ms > SLOW_MS) note("move", { ms, skipped }); // the browser stood still (#681, #738)
    };
    void transition.finished.then(done, done);
    return transition;
  };
}

/**
 * The picture (`.art`) in this link grows into the page it opens, and back. On that page the picture has the class
 * `grown`. There is one at a time, or the browser leaves the movement out.
 */
export function growFrom(link: Element): void {
  if (last) last.style.viewTransitionName = "";
  last = link.querySelector<HTMLElement>(".art") ?? undefined;
  if (last) last.style.viewTransitionName = "card";
}
