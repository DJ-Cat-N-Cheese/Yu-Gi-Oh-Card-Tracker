import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../api/client";
import type { components } from "../api/schema";
import type { Library } from "./library";
import type { TotalValue } from "./money";
import { isUncertain } from "./query/evaluate";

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

export interface Contents {
  /** The stacks with copies, the most valuable first. */
  stacks: number[];
  copies: number;
  value: TotalValue;
}

export const NO_CONTENTS: Contents = { stacks: [], copies: 0, value: { amount: 0, currency: "EUR", uncertain: 0, copiesWithoutPrice: 0 } };

/** What is in each storage. The key null: in none. */
export function contentsOf(library: Library): Map<string | null, Contents> {
  const { printings, stacks } = library;
  const found = new Map<string | null, Contents>();
  stacks.printing.forEach((printing, stack) => {
    const quantity = stacks.quantity[stack]!;
    if (quantity <= 0) return;
    const name = storageOf(library, stack);
    const one = found.get(name) ?? { ...NO_CONTENTS, stacks: [], value: { ...NO_CONTENTS.value } };
    found.set(name, one);
    one.stacks.push(stack);
    one.copies += quantity;
    const cents = printings.cents[printing]!;
    if (cents < 0) one.value.copiesWithoutPrice += quantity;
    else {
      one.value.amount += (cents * quantity) / 100;
      if (isUncertain(printings.priceState[printing]!)) one.value.uncertain += (cents * quantity) / 100;
    }
  });
  for (const { stacks: some } of found.values()) some.sort((a, b) => printings.cents[stacks.printing[b]!]! - printings.cents[stacks.printing[a]!]! || a - b);
  return found;
}
