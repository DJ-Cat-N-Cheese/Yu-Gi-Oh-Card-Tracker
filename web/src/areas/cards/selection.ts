import type { components } from "../../api/schema";
import { keyOf } from "../../data/collectionChange";
import { entryOf, type Library, printingName } from "../../data/library";
import type { Result, View } from "../../data/query/evaluate";

type Operation = components["schemas"]["BatchRequest"]["operations"][number];

/**
 * What is selected: so many copies of each stack, by the key of the stack. A tile or a line only ticks the copies that
 * it shows, and they stay selected when another search or view shows them differently or not at all.
 */
export type Picked = ReadonlyMap<string, number>;
export const NOTHING: Picked = new Map();

export interface Pick {
  stack: number;
  copies: number;
}

export const copiesPicked = (picks: readonly Pick[]): number => picks.reduce((sum, { copies }) => sum + copies, 0);

/** What a row is called. Positions change when another device changes the collection; these names do not. */
export function rowKey(library: Library, view: View, card: number, printing: number, stack: number): string {
  if (view === "cards") return `${library.cards.id[card]}`;
  if (view === "stacks") return library.collection && stack >= 0 ? keyOf(library.collection, stack) : "";
  const { code, rarity, image } = printingName(library, printing);
  return JSON.stringify([library.cards.id[card], code, rarity, image ?? null]);
}

/** The stacks behind each row. `stacks` is the same question asked for stacks, so the filters hold here too. */
export function stacksByRow(library: Library, view: View, stacks: Result): Map<string, number[]> {
  const rows = new Map<string, number[]>();
  stacks.stack.forEach((stack, row) => {
    if (stack < 0 || stacks.copies[row]! <= 0) return;
    const key = rowKey(library, view, stacks.card[row]!, stacks.printing[row]!, stack);
    const known = rows.get(key);
    if (known) known.push(stack);
    else rows.set(key, [stack]);
  });
  return rows;
}

/** The stacks of the open collection by their keys. */
export function stacksByKey({ collection, stacks }: Library): Map<string, number> {
  const found = new Map<string, number>();
  if (collection) stacks.quantity.forEach((copies, stack) => { if (copies > 0) found.set(keyOf(collection, stack), stack); });
  return found;
}

/** What of it is still there, never more than was selected. */
export function picksIn(library: Library, byKey: ReadonlyMap<string, number>, picked: Picked): Pick[] {
  return [...picked].flatMap(([key, copies]) => {
    const stack = byKey.get(key);
    return stack === undefined ? [] : [{ stack, copies: Math.min(copies, library.stacks.quantity[stack]!) }];
  });
}

/** All copies of these stacks more, or none of them any more. The others stay as they are. */
export function ticked(library: Library, picked: Picked, stacks: readonly number[], on: boolean): Picked {
  const next = new Map(picked);
  for (const stack of stacks) {
    const key = keyOf(library.collection!, stack);
    if (on) next.set(key, library.stacks.quantity[stack]!);
    else next.delete(key);
  }
  return next;
}

/** Takes out what was changed or removed, once that is saved. What was selected meanwhile stays. */
export function withoutSaved(library: Library, saved: readonly Pick[]): (now: Picked | undefined) => Picked | undefined {
  const keys = new Set(saved.map(({ stack }) => keyOf(library.collection!, stack))); // later these stacks may have other numbers
  return (now) => now && new Map([...now].filter(([key]) => !keys.has(key)));
}

/** Puts back what was set aside for a move that was not saved, beside what was selected meanwhile. */
export function putBack(library: Library, aside: readonly Pick[]): (now: Picked | undefined) => Picked | undefined {
  const keys = aside.map(({ stack, copies }) => [keyOf(library.collection!, stack), copies] as const);
  return (now) => now && new Map([...now, ...keys.map(([key, copies]) => [key, (now.get(key) ?? 0) + copies] as const)]);
}

/** How the box of a row stands: `some` if only a part of its copies is selected. */
export function tickOf(library: Library, picked: Picked, stacks: readonly number[]): { checked: boolean; some: boolean } {
  const all = stacks.map((stack) => ({ has: picked.get(keyOf(library.collection!, stack)) ?? 0, of: library.stacks.quantity[stack]! }));
  const checked = all.length > 0 && all.every(({ has, of }) => has >= of);
  return { checked, some: !checked && all.some(({ has }) => has > 0) };
}

export const removeOperations = (library: Library, picks: readonly Pick[]): Operation[] =>
  picks.map(({ stack, copies }) => ({ op: "remove", entry: entryOf(library, stack), ...(copies < library.stacks.quantity[stack]! && { quantity: copies }) }));

/** "5 not in this search, 2 gone" */
export const outsideWords = (hidden: number, gone: number): string | undefined =>
  [hidden > 0 && `${hidden.toLocaleString("en-US")} not in this search`, gone > 0 && `${gone.toLocaleString("en-US")} gone`].filter(Boolean).join(", ") || undefined;
