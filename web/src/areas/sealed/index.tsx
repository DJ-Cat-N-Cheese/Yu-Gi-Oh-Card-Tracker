import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/sealed", lazy: () => import("./SealedPage") },
];
