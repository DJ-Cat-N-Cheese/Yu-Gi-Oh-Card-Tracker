import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/scan", lazy: () => import("./ScanPage") },
  { path: "/scan/session", lazy: () => import("./SessionPage") },
];

/** Scanned pictures that an earlier visit did not get to the server go now, on whatever page. Only then is the sending loaded. */
export function sendKeptPictures(): void {
  void import("./keptPictures")
    .then(({ keptPictures }) => keptPictures?.any())
    .then((some) => (some ? import("./sending") : undefined))
    .catch(() => undefined); // a browser that keeps nothing has nothing to send
}
