import { useSyncExternalStore } from "react";

import type { components } from "../../api/schema";
import type { CollectionChange } from "../../data/collectionChange";
import { type Coming, isSame, type Kind, kindOfAnswer } from "./stacks";

type CollectionStack = components["schemas"]["CollectionStack"];

export interface Touched {
  /** The copies there were before the first change made here. */
  before: number;
  /** What they are, also when none is left. */
  kind: Kind;
  /** What was paid for them and when, for one that is put back. */
  paid: number | null;
  bought: string | null;
}
/** Per stack, by its key. The one that was changed last stands last. */
export type Added = ReadonlyMap<string, Touched>;

/** Per collection what was added and taken out by hand since the app was opened, so it is still there after a look at a card. */
const all = new Map<string, Added>();
const NOTHING: Added = new Map();
const listeners = new Set<() => void>();

function set(file: string, next: Added): void {
  all.set(file, next);
  listeners.forEach((listener) => listener());
}

const touched = (stack: CollectionStack, before: number): Touched => ({ before, kind: kindOfAnswer(stack), paid: stack.purchase_price ?? null, bought: stack.purchase_date ?? null });

/** `gone`: the stacks that copies were taken from, as they were, by key. An answer only names those that are gone. */
export function rememberAdded(file: string, { changed, removed }: Pick<CollectionChange, "changed" | "removed">, steps: readonly Coming[], gone: ReadonlyMap<string, Touched> = NOTHING): void {
  const next = new Map(all.get(file));
  const net = (kind: Kind) => steps.reduce((sum, one) => sum + (isSame(one.kind, kind) ? one.copies : 0), 0);
  const put = (key: string, what: Touched) => {
    next.delete(key);
    next.set(key, what);
  };
  for (const stack of changed) {
    const now = net(kindOfAnswer(stack));
    if (now !== 0) put(stack.key, touched(stack, next.get(stack.key)?.before ?? stack.quantity - now));
  }
  for (const key of removed) {
    const known = next.get(key) ?? gone.get(key);
    if (known && net(known.kind) < 0) put(key, known);
  }
  set(file, next);
}

export const forgetAdded = (file: string): void => set(file, NOTHING);

export const addedOf = (file: string): Added => all.get(file) ?? NOTHING;
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};
export const useAdded = (file: string): Added => useSyncExternalStore(subscribe, () => addedOf(file));
