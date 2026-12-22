import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/sealed", lazy: () => import("./SealedPage") },
  { path: "/sealed/openings/:openingId", lazy: () => import("./OpeningPage") },
  { path: "/sealed/openings/:openingId/cards", lazy: () => import("./OpeningCardsPage") },
];
