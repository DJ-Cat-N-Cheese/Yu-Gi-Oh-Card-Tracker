import type { components } from "../../api/schema";
import { keyOf } from "../../data/collectionChange";
import { entryOf, type Library, printingName } from "../../data/library";
import type { Result, View } from "../../data/query/evaluate";

type Operation = components["schemas"]["BatchRequest"]["operations"][number];
/** The server takes this many in one change, and one change is one Undo. */
export const MOST_AT_ONCE = 1000;

/** What a ticked row is called. Positions change when another device changes the collection; these names do not. */
export function rowKey(library: Library, view: View, card: number, printing: number, stack: number): string {
  if (view === "cards") return `${library.cards.id[card]}`;
  if (view === "stacks") return library.collection && stack >= 0 ? keyOf(library.collection, stack) : "";
  const { code, rarity, image } = printingName(library, printing);
  return JSON.stringify([library.cards.id[card], code, rarity, image ?? null]);
}

/** The stacks behind the ticked rows. `stacks` is the same question asked for stacks, so the filters hold here too. */
export function chosenStacks(library: Library, view: View, stacks: Result, keys: ReadonlySet<string>): number[] {
  return [...stacks.stack].filter((stack, row) => stack >= 0 && stacks.copies[row]! > 0 && keys.has(rowKey(library, view, stacks.card[row]!, stacks.printing[row]!, stack)));
}

export const copiesIn = (library: Library, stacks: readonly number[]): number => stacks.reduce((sum, stack) => sum + library.stacks.quantity[stack]!, 0);

/** Copies that are there already stay as they are, with their place in it. */
export function toMove(library: Library, stacks: readonly number[], storage: string | null): number[] {
  return stacks.filter((stack) => (library.storages[library.stacks.storage[stack]!]?.name ?? null) !== storage);
}

export const moveOperations = (library: Library, stacks: readonly number[], storage: string | null): Operation[] =>
  stacks.map((stack) => ({ op: "move", entry: entryOf(library, stack), to_storage: storage, quantity: library.stacks.quantity[stack]! }));

export const removeOperations = (library: Library, stacks: readonly number[]): Operation[] =>
  stacks.map((stack) => ({ op: "remove", entry: entryOf(library, stack) }));
