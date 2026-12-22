import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/cards", lazy: () => import("./CollectionPage") },
];
