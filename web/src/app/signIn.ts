import { loadLater } from "../ui/loadLater";

/** Who is signed in does not need it at the start. It is fetched ahead, so the window is there when a session ends. */
export const { start: loadSignIn, useLater: useSignInPage } = loadLater(() => import("./SignInPage"));
