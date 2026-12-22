import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/scan", lazy: () => import("./ScanPage") },
  { path: "/scan/session", lazy: () => import("./SessionPage") },
];
