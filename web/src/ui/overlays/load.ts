import { loadLater } from "../loadLater";

/**
 * Menus, dialogs, messages and tooltips come from a library that is larger than the rest of the frame. They are
 * one file that is fetched when the browser has nothing else to do (`app/idle.ts`). Whoever needs a part
 * earlier gets a reaction at once and the part as soon as the file is there.
 */
export const { start: loadOverlays, useLater: useOverlays } = loadLater(() => import("./index"));
