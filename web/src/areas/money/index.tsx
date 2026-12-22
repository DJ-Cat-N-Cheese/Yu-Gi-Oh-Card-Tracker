import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/money", lazy: () => import("./ResultsPage") },
  { path: "/money/check", lazy: () => import("./CheckPage") },
  { path: "/money/purchases", lazy: () => import("./PurchasesPage") },
  { path: "/money/sellers", lazy: () => import("./SellersPage") },
  { path: "/money/purchases/:orderId", lazy: () => import("./PurchasePage") },
];
