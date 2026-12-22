import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/decks", lazy: () => import("./DecksPage") },
  { path: "/decks/*", lazy: () => import("./DeckPage") },
];
