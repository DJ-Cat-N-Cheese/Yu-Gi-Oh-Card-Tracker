import { useSyncExternalStore } from "react";

import type { components } from "../../api/schema";
import type { CollectionChange } from "../../data/collectionChange";
import { followRenames, nameNow } from "../../data/renames";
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

/** A saved change that took copies out of one stack and did nothing else. */
export interface Out {
  /** Its `undo_id`. */
  id: string;
  from: number;
  to: number;
}
/** By the file and the key of the stack, the newest last. */
const outs = new Map<string, Out[]>();
const nameOf = (file: string, key: string) => `${file} ${key}`;
followRenames((from, to) => {
  if (from === to) return;
  const list = all.get(from);
  all.delete(from);
  set(to, list ?? NOTHING);
  for (const [name, known] of outs) {
    if (!name.startsWith(nameOf(from, ""))) continue;
    outs.delete(name);
    outs.set(nameOf(to, name.slice(from.length + 1)), known);
  }
});
/** The Undo goes to the file that the change was made in, whatever that is called now. A new one can have the old name. */
const isOf = (file: string, { id }: Out): boolean => !id.includes("#") || nameNow(id).startsWith(`${file}#`);

export function noteOut(file: string, key: string, out: Out): void {
  if (out.to < out.from) outs.set(nameOf(file, key), [...(outs.get(nameOf(file, key)) ?? []), out]);
}

/** Of a stack that is gone: the last changes, the oldest first, if together they took out exactly so many. They are to be undone now. */
export function takeOuts(file: string, key: string, copies: number): Out[] | undefined {
  const known = outs.get(nameOf(file, key)) ?? [];
  let at = known.length;
  let left = 0;
  while (left < copies && known[at - 1]?.to === left && isOf(file, known[at - 1]!)) left = known[--at]!.from;
  if (copies === 0 || left !== copies) return undefined;
  outs.set(nameOf(file, key), known.slice(0, at));
  return known.slice(at);
}

/** The last change that took copies out of a stack, if they are no more than `copies`. It is to be undone now; only the server knows whether that is still possible. */
export function takeLastOut(file: string, key: string, copies: number): Out | undefined {
  const known = outs.get(nameOf(file, key)) ?? [];
  const last = known.at(-1);
  if (!last || last.from - last.to > copies || !isOf(file, last)) return undefined;
  outs.set(nameOf(file, key), known.slice(0, -1));
  return last;
}
/** The stack went another way since, so none of them can be undone. */
export const forgetOuts = (file: string, key: string): void => void outs.delete(nameOf(file, key));

const touched = (stack: CollectionStack, before: number): Touched => ({ before, kind: kindOfAnswer(stack), paid: stack.purchase_price ?? null, bought: stack.purchase_date ?? null });

/** `gone`: the stacks that copies were taken from, as they were, by key. An answer only names those that are gone. */
export function rememberAdded(file: string, { changed, removed, undo_id: id }: Pick<CollectionChange, "changed" | "removed" | "undo_id">, steps: readonly Coming[], gone: ReadonlyMap<string, Touched> = NOTHING): void {
  const next = new Map(all.get(file));
  const net = (kind: Kind) => steps.reduce((sum, one) => sum + (isSame(one.kind, kind) ? one.copies : 0), 0);
  const put = (key: string, what: Touched) => {
    next.delete(key);
    next.set(key, what);
  };
  const isAlone = changed.length + removed.length === 1;
  for (const stack of changed) {
    const now = net(kindOfAnswer(stack));
    if (isAlone && id) noteOut(file, stack.key, { id, from: stack.quantity - now, to: stack.quantity });
    if (now !== 0) put(stack.key, touched(stack, next.get(stack.key)?.before ?? stack.quantity - now));
  }
  for (const key of removed) {
    const known = next.get(key) ?? gone.get(key);
    if (!known || net(known.kind) >= 0) continue;
    put(key, known);
    if (isAlone && id) noteOut(file, key, { id, from: -net(known.kind), to: 0 });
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
