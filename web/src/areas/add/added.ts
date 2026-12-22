import { useSyncExternalStore } from "react";

import type { components } from "../../api/schema";
import { type AddOperation, isStackOf } from "./copies";

type CollectionStack = components["schemas"]["CollectionStack"];
/** Per stack the copies there were before the first one was added here. The last one added stands last. */
export type Added = ReadonlyMap<string, number>;

/** Per collection what was added by hand since the app was opened, so it is still there after a look at a card. */
const all = new Map<string, Added>();
const NOTHING: Added = new Map();
const listeners = new Set<() => void>();

function set(file: string, next: Added): void {
  all.set(file, next);
  listeners.forEach((listener) => listener());
}

export function rememberAdded(file: string, changed: readonly CollectionStack[], operations: readonly AddOperation[]): void {
  const next = new Map(all.get(file));
  for (const stack of changed) {
    const now = operations.reduce((sum, one) => sum + (isStackOf(stack, one) ? one.quantity : 0), 0);
    if (now === 0) continue;
    const before = next.get(stack.key) ?? stack.quantity - now;
    next.delete(stack.key);
    next.set(stack.key, before);
  }
  set(file, next);
}

export const forgetAdded = (file: string): void => set(file, NOTHING);

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};
export const useAdded = (file: string): Added => useSyncExternalStore(subscribe, () => all.get(file) ?? NOTHING);
