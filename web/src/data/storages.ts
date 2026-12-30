import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../api/client";
import type { components } from "../api/schema";
import type { Library } from "./library";
import type { TotalValue } from "./money";
import { ValueSum } from "./money";

export type Storage = components["schemas"]["StorageWithCount"];

/** The storages of a collection with what they are like inside. Their cards are in the `Library`. */
export const storagesQuery = (file: string) =>
  queryOptions({
    queryKey: ["collections", file, "storage"],
    queryFn: ({ signal }) => take(api.GET("/api/v1/collections/{filename}/storage", { params: { path: { filename: file } }, signal })),
  });

/** Whether the server has a storage of this name already: only the very same name, without spaces around it. */
export const storageNamed = (names: readonly string[], name: string): boolean => names.includes(name.trim());

/** The same library with only these stacks; every position stays what it is, so `evaluate` and the pages can use both. */
export function onlyStacks(library: Library, keep: (stack: number) => boolean): Library {
  return { ...library, stacks: { ...library.stacks, quantity: library.stacks.quantity.map((quantity, stack) => (keep(stack) ? quantity : 0)) } };
}

/** Null: in no storage. */
export const storageOf = ({ storages, stacks }: Library, stack: number): string | null => storages[stacks.storage[stack]!]?.name ?? null;

export interface Contents {
  /** The stacks with copies, the most valuable first. */
  stacks: number[];
  copies: number;
  value: TotalValue;
}

export const NO_CONTENTS: Contents = { stacks: [], copies: 0, value: new ValueSum().value };

/** What is in each storage. The key null: in none. */
export function contentsOf(library: Library): Map<string | null, Contents> {
  const { printings, stacks } = library;
  const found = new Map<string | null, Contents>();
  const sums = new Map<Contents, ValueSum>();
  stacks.printing.forEach((printing, stack) => {
    const quantity = stacks.quantity[stack]!;
    if (quantity <= 0) return;
    const name = storageOf(library, stack);
    const one = found.get(name) ?? { ...NO_CONTENTS, stacks: [] };
    found.set(name, one);
    const sum = sums.get(one) ?? new ValueSum();
    sums.set(one, sum);
    one.stacks.push(stack);
    one.copies += quantity;
    sum.add(printings.cents[printing]!, printings.priceState[printing]!, quantity);
  });
  for (const [one, sum] of sums) one.value = sum.value;
  for (const { stacks: some } of found.values()) some.sort((a, b) => printings.cents[stacks.printing[b]!]! - printings.cents[stacks.printing[a]!]! || a - b);
  return found;
}
