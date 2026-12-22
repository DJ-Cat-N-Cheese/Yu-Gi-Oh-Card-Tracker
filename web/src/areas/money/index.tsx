import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/money", lazy: () => import("./ResultsPage") },
  { path: "/money/purchases", lazy: () => import("./PurchasesPage") },
  { path: "/money/purchases/:orderId", lazy: () => import("./PurchasePage") },
];
