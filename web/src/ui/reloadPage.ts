import { keepBad } from "./say";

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
