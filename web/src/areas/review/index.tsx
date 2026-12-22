import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/review", lazy: () => import("./ReviewPage") },
];
