import { createBrowserRouter, matchRoutes, type RouteObject } from "react-router";

import { isConnectionLost } from "../api/connection";
import { routes as add } from "../areas/add";
import { routes as card } from "../areas/card";
import { routes as cards } from "../areas/cards";
import { routes as catalog } from "../areas/catalog";
import { routes as decks } from "../areas/decks";
import { routes as history } from "../areas/history";
import { routes as home } from "../areas/home";
import { routes as imports } from "../areas/import";
import { routes as lab } from "../areas/lab";
import { routes as money } from "../areas/money";
import { routes as playtest } from "../areas/playtest";
import { routes as review } from "../areas/review";
import { routes as scan } from "../areas/scan";
import { routes as sealed } from "../areas/sealed";
import { routes as sets } from "../areas/sets";
import { routes as settings } from "../areas/settings";
import { routes as storage } from "../areas/storage";
import { routes as updates } from "../areas/updates";
import { setAhead } from "../ui/ahead";
import { styled } from "../ui/styled";
import { ErrorPage, NotFound } from "./ErrorPage";
import { MORE } from "./nav";
import { Shell } from "./Shell";

const AREAS = [
  home, cards, card, storage, sealed, sets, add, scan, lab, review, imports, decks, playtest, money, history, updates, catalog, settings,
].flat();

const withStyles = (route: RouteObject): RouteObject => {
  const { lazy } = route;
  return typeof lazy === "function" ? { ...route, lazy: () => styled(lazy()) } : route;
};

const DEV_PAGES: RouteObject[] = __DEV_PAGES__ ? [{ path: "/dev/components", lazy: () => import("./DevComponents") }] : [];

export const ROUTES: RouteObject[] = [
  {
    element: <Shell />,
    errorElement: <ErrorPage />, // the frame itself failed
    HydrateFallback: () => null,
    children: [
      {
        errorElement: <ErrorPage />, // a page failed; the menu stays
        children: [
          ...AREAS,
          { path: MORE, lazy: () => import("./MorePage") },
          ...DEV_PAGES,
          { path: "*", element: <NotFound /> },
        ].map(withStyles),
      },
    ],
  },
];

/** A page can export `ahead`, for what it shows first. */
export type Ahead = (params: Record<string, string | undefined>, search: URLSearchParams) => void;

setAhead((to) => {
  if (isConnectionLost()) return; // a browser never asks twice for a file that failed
  const { pathname, search } = new URL(to, window.location.origin);
  for (const { route, params } of matchRoutes(ROUTES, pathname) ?? []) {
    if (typeof route.lazy !== "function") continue;
    route.lazy().then((page) => (page as { ahead?: Ahead }).ahead?.(params, new URLSearchParams(search)), () => undefined);
  }
});

let router: ReturnType<typeof createBrowserRouter> | undefined;

/** Made on first use, because it starts to load the current page at once. */
export function appRouter() {
  router ??= createBrowserRouter(ROUTES);
  return router;
}
