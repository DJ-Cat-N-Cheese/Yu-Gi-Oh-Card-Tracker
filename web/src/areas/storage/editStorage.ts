import { api, take } from "../../api/client";
import { ApiError } from "../../api/errors";
import type { Once } from "../../data/change";
import { type CollectionChange, takeChange } from "../../data/collectionChange";
import type { Storage } from "../../data/storages";

export const NEW = { set_code: null, image_path: null, card_count: 0 } as unknown as Storage;
export type Layout = "none" | "binder" | "box";
export interface Section {
  id: string;
  name: string;
  /** Its name until now; undefined for a new one. */
  was?: string;
}
export interface Form {
  name: string;
  type: string;
  description: string;
  layout_type: Layout;
  pages: number | null;
  rows: number | null;
  cols: number | null;
  dividers: string[];
}
export interface Edited {
  storage: Storage | undefined;
  body: Form;
  renamed: Record<string, string | null>;
  /** Null takes the present one away. */
  photo: File | null | undefined;
}

let made = 0;
export const newId = () => `section-${made++}`;


const WHAT = ["name", "type", "description", "layout_type", "pages", "rows", "cols", "dividers", "image_path"] as const;
export const isSame = (one: unknown, other: unknown): boolean => JSON.stringify(one ?? null) === JSON.stringify(other ?? null);
const isUnchanged = (one: Storage, other: Storage): boolean => WHAT.every((what) => isSame(one[what], other[what]));

/** Only what was changed here, so that everything else stays as another device may have made it. */
export function changesOf(before: Storage, body: Form, renamed: Edited["renamed"], photo: Edited["photo"]) {
  const was = { ...before, layout_type: before.layout_type ?? "none", dividers: before.dividers ?? [] };
  const inside = (["layout_type", "pages", "rows", "cols", "dividers"] as const).some((what) => !isSame(body[what], was[what])) || Object.keys(renamed).length > 0;
  return {
    ...(body.name !== before.name && { name: body.name }),
    ...(body.type !== before.type && { type: body.type }),
    ...(body.description !== (before.description ?? "") && { description: body.description }),
    ...(inside && { layout_type: body.layout_type, pages: body.pages, rows: body.rows, cols: body.cols, dividers: body.dividers, renamed_dividers: renamed }),
    ...(photo === null && { image_path: null }),
  };
}

/** The sections of the form after another device changed them: what is new there comes in, what is gone there goes. */
export function mergedSections(mine: readonly Section[], before: readonly string[], now: readonly string[]): Section[] {
  const kept = mine.filter(({ was }) => was === undefined || !before.includes(was) || now.includes(was));
  return [...kept, ...now.filter((one) => !before.includes(one) && kept.every(({ name }) => name !== one)).map((one) => ({ id: newId(), name: one, was: one }))];
}

const TRIES = 3;
/** Saves on top of exactly the storage that the form started with. If it is another one by now, nothing is saved. */
export async function saveOnTop(file: string, before: Storage, changes: ReturnType<typeof changesOf>, once: Once, revisions: Map<string, string>): Promise<CollectionChange> {
  const params = { path: { filename: file, name: before.name } };
  const key = once["Idempotency-Key"];
  for (let time = 1; ; time++) {
    // An earlier try may have been saved. It is repeated as it was, else its own change would look like one of another device.
    if (!revisions.has(key)) {
      const { data: now, error, response } = await api.GET("/api/v1/collections/{filename}/storage/{name}", { params });
      if (!now) throw new ApiError(response.status, error as never, response.headers);
      if (!isUnchanged(before, now)) throw new ApiError(412, { code: "revision_changed", detail: "It was changed on another device. This is how it is now, with your changes. Look at it and save again.", current: now } as never);
      revisions.set(key, response.headers.get("ETag") ?? "*");
    }
    try {
      return await takeChange(take(api.PATCH("/api/v1/collections/{filename}/storage/{name}", { params: { ...params, query: { response: "summary" } }, body: changes, headers: { ...once, "If-Match": revisions.get(key)! } })));
    } catch (error) {
      if (!(error instanceof ApiError) || error.code !== "revision_changed") throw error;
      revisions.delete(key); // something else in the collection may have changed
      if (time === TRIES) throw error;
    }
  }
}
