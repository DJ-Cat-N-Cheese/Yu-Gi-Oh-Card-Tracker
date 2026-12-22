import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/scan/lab", lazy: () => import("./LabPage") },
];
