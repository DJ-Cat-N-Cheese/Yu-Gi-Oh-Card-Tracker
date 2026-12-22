import { loadLater } from "../ui/loadLater";

/** Most visits are signed in already. The frame loads it ahead: when a session ends, it has to be there at once. */
export const signInPage = loadLater(() => import("./SignInPage"));
