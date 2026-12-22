import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../api/client";
import type { components } from "../api/schema";
import type { Library } from "./library";

export type Storage = components["schemas"]["StorageWithCount"];

/** The storages of a collection with what they are like inside. Their cards are in the `Library`. */
export const storagesQuery = (file: string) =>
  queryOptions({
    queryKey: ["collections", file, "storage"],
    queryFn: ({ signal }) => take(api.GET("/api/v1/collections/{filename}/storage", { params: { path: { filename: file } }, signal })),
  });

/** The same library with only these stacks; every position stays what it is, so `evaluate` and the pages can use both. */
export function onlyStacks(library: Library, keep: (stack: number) => boolean): Library {
  return { ...library, stacks: { ...library.stacks, quantity: library.stacks.quantity.map((quantity, stack) => (keep(stack) ? quantity : 0)) } };
}

/** Null: in no storage. */
export const storageOf = ({ storages, stacks }: Library, stack: number): string | null => storages[stacks.storage[stack]!]?.name ?? null;
