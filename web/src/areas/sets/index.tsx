import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/sets", lazy: () => import("./SetsPage") },
  { path: "/sets/:code", lazy: () => import("./SetPage") },
];
