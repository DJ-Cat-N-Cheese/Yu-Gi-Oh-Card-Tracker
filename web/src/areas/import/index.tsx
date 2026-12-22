import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/import", lazy: () => import("./ImportPage") },
  { path: "/import/:importId", lazy: () => import("./DraftPage") },
  { path: "/import/:importId/rows", lazy: () => import("./RowsPage") },
  { path: "/import/:importId/columns", lazy: () => import("./ColumnsPage") },
];
