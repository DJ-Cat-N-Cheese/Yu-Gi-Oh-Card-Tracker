import { keepBad, keepReplaced } from "./say";

const WAIT_MS = 5_000;

/**
 * Loads the page anew after a file of the app could not be loaded. Safari remembers a file that was fetched
 * ahead and failed, also after a reload; only asking for it anew ends that. Messages about failures stay.
 */
export async function reloadPage(): Promise<void> {
  const files = document.querySelectorAll<HTMLLinkElement>("link[rel=modulepreload]");
  await Promise.allSettled([...files].map(({ href }) => fetch(href, { cache: "reload", signal: AbortSignal.timeout(WAIT_MS) })));
  keepBad();
  window.location.reload();
}

let leaving = false;
/** The data was replaced. What was typed here belongs to the old data and cannot be saved any more, so the browser does not ask. */
export function reloadReplaced(): void {
  if (leaving) return;
  leaving = true;
  window.addEventListener("beforeunload", (event) => event.stopImmediatePropagation(), { capture: true });
  keepReplaced();
  window.location.reload();
}
