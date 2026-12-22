import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/storage", lazy: () => import("./StoragesPage") },
  { path: "/storage/:name", lazy: () => import("./StoragePage") },
];
