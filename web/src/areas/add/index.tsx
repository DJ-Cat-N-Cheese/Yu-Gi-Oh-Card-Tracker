import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/add", lazy: () => import("./AddByHandPage") },
  { path: "/add/collection", lazy: () => import("./WholePage") },
];
