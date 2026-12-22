import { loadLater } from "../../ui/loadLater";

export type CollectionTask = "new" | "rename" | "export" | "delete" | "deleted";
/** The windows for a whole collection: opened from its menu in the bar at the top, and where there is none yet. */
export const collectionWindows = loadLater(() => import("./CollectionWindows"));
