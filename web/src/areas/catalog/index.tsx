import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/catalog", lazy: () => import("./CatalogPage") },
];
