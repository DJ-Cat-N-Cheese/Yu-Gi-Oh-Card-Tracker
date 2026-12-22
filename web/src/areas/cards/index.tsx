import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/cards", lazy: () => import("./CollectionPage") },
  { path: "/collections/merge", lazy: () => import("./MergePage") },
];
