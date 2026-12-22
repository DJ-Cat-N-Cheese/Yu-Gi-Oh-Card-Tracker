import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/playtest", lazy: () => import("./PlaytestPage") },
];
