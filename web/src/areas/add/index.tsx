import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/add", lazy: () => import("./AddByHandPage") },
];
