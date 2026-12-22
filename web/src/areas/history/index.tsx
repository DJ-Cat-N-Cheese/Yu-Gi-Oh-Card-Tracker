import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/history", lazy: () => import("./HistoryPage") },
];
