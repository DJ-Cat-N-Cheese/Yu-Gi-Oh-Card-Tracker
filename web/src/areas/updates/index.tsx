import type { RouteObject } from "react-router";

export const routes: RouteObject[] = [
  { path: "/updates", lazy: () => import("./UpdatesPage") },
  { path: "/updates/questions", lazy: () => import("./QuestionsPage") },
];
