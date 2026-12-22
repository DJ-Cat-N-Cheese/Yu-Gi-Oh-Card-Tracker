import type { QueryClient } from "@tanstack/react-query";

const QUIET_MS = 400;

/**
 * Runs `task` once the page is done with its own work: no request running, every picture in view loaded, the
 * browser idle. So what is fetched ahead never competes with the first cards or the first search.
 */
export function whenQuiet(client: QueryClient, task: () => void): () => void {
  let timer: ReturnType<typeof setTimeout>;
  let quietSince: number | undefined;
  const look = () => {
    const now = performance.now();
    if (client.isFetching() > 0 || document.readyState !== "complete" || document.hidden || picturesMissing()) quietSince = undefined;
    else quietSince ??= now;
    if (quietSince === undefined || now - quietSince < QUIET_MS) timer = setTimeout(look, QUIET_MS / 2);
    else if ("requestIdleCallback" in window) requestIdleCallback(task, { timeout: 2000 });
    else task(); // Safari
  };
  timer = setTimeout(look, QUIET_MS / 2);
  return () => clearTimeout(timer);
}

function picturesMissing(): boolean {
  return [...document.images].some((image) => !image.complete && image.getBoundingClientRect().top < window.innerHeight);
}
