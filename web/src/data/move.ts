import { type QueryClient, useQueryClient } from "@tanstack/react-query";
import { useRef } from "react";

import type { components } from "../api/schema";
import { counted } from "../ui/Figures";
import { type Batch, MOST_AT_ONCE, useBatches } from "./batches";
import { cardOfKey, keyOf, nothingOnTop, type OnTop, patched, showOnTop } from "./collectionChange";
import { collectionKey } from "./keys";
import { entryOf, type Library } from "./library";
import { usePreferences, useRememberChoice, withStorage } from "./preferences";
import { reload } from "./refresh";

type Schemas = components["schemas"];
type Collection = Schemas["CompactCollection"];

export const copiesIn = (library: Library, stacks: readonly number[]): number => stacks.reduce((sum, stack) => sum + library.stacks.quantity[stack]!, 0);

/** Copies that are there already stay as they are, with their place in it. */
export function toMove(library: Library, stacks: readonly number[], storage: string | null): number[] {
  return stacks.filter((stack) => (library.storages[library.stacks.storage[stack]!]?.name ?? null) !== storage);
}

/** "Azure Wizard", "Azure Wizard and Test Dragon", "Azure Wizard and 3 other cards". */
export function cardsIn({ cards, printings, stacks: { printing } }: Library, stacks: readonly number[]): string {
  const [first = "", second, ...more] = [...new Set(stacks.map((stack) => cards.name[printings.card[printing[stack]!]!]!))];
  return second === undefined ? first : `${first} and ${more.length === 0 ? second : `${more.length + 1} other cards`}`;
}

/** Where some copies go. Without `copies` all of the stack. */
export interface Place {
  stack: number;
  /** Null: out of every storage. */
  to: string | null;
  /** The slot or section there. */
  position?: string | null;
  copies?: number;
}

/** `leftOf`: how many copies a stack has, if this is known better than the page shows it. */
export const moveOperations = (library: Library, places: readonly Place[], leftOf = (stack: number): number => library.stacks.quantity[stack]!): Schemas["BatchRequest"]["operations"] =>
  places.map(({ stack, to, position, copies }) => ({
    op: "move", entry: { ...entryOf(library, stack), expected_quantity: leftOf(stack) }, to_storage: to, to_position: position ?? null, quantity: Math.min(copies ?? Infinity, leftOf(stack)),
  }));

export interface Target {
  /** Null: out of every storage. */
  to: string | null;
  /** The section or slot there. */
  position?: string | null;
  /** The storage does not exist yet. It is made in the same step, and goes with its undo. */
  make?: "Binder" | "Box";
}
interface Move {
  make?: { name: string; type: string };
}
/** A stack by its key, because the numbers of the stacks change with every answer. */
interface Where {
  key: string;
  to: string | null;
  position?: string | null;
  copies?: number;
}

const euros = (cents: number | null | undefined) => (cents === null || cents === undefined ? null : cents / 100);

/** Fast moves are said together, as long as they go the same way. */
function sameMove({ collection, storages, stacks }: Library, places: readonly Place[], count: number): NonNullable<Batch["same"]> {
  const { file } = collection!;
  const to = places[0]!.to;
  const isOneWay = places.every((one) => one.to === to && (storages[stacks.storage[one.stack]!]?.name ?? null) !== to);
  if (!isOneWay) return { kind: `moved in ${file}`, count, all: (sum) => `Moved ${counted(sum, "copy")}` };
  if (to === null) return { kind: `taken out in ${file}`, count, all: (sum) => `Took ${counted(sum, "copy")} out` };
  return { kind: `moved in ${file} to ${to}`, count, all: (sum) => `Moved ${counted(sum, "copy")} to ${to}` };
}

/** The collection as it will be, shown until the server has answered. Copies that are equal there become one stack. */
export function movedHere(collection: Collection, moves: readonly Where[], make?: Move["make"]): Collection | undefined {
  const { entries } = collection;
  type Stack = Schemas["CollectionStack"];
  const stacks = new Map<string, Stack>();
  const cards = new Set(moves.map(({ key }) => cardOfKey(key))); // the others stay as they are
  entries.card_id.forEach((card, stack) => {
    if (!cards.has(card)) return;
    const key = keyOf(collection, stack);
    const same = stacks.get(key);
    const at = entries.storage[stack] ?? null;
    stacks.set(key, {
      key, card_id: entries.card_id[stack]!, name: collection.names[entries.card_id[stack]!] ?? "", variant_id: entries.variant_id[stack]!,
      set_code: entries.set_code[stack]!, rarity: collection.rarities[entries.rarity[stack]!]!, image_id: entries.image_id[stack] ?? null,
      quantity: (same?.quantity ?? 0) + entries.quantity[stack]!, condition: collection.conditions[entries.condition[stack]!]!,
      language: collection.languages[entries.language[stack]!]!, first_edition: entries.first_edition[stack]!,
      storage_location: at === null ? null : collection.storages[at]!.name, storage_position: entries.position[stack] ?? null,
      purchase_price: euros(entries.paid_cents[stack]), purchase_date: entries.bought[stack] ?? null, scanned_at: entries.added[stack] ?? null,
    } as Stack);
  });
  const touched = new Set<string>();
  for (const { key, to, position = null, copies = Infinity } of moves) {
    const from = stacks.get(key);
    if (!from) continue;
    const place = `${from.storage_location ?? ""}|${from.storage_position ?? ""}`;
    const there = `${key.slice(0, key.length - place.length)}${to ?? ""}|${position ?? ""}`;
    if (there === key) continue;
    const quantity = Math.min(copies, from.quantity);
    stacks.set(there, { ...(stacks.get(there) ?? { ...from, key: there, storage_location: to, storage_position: position }), quantity: (stacks.get(there)?.quantity ?? 0) + quantity });
    stacks.set(key, { ...from, quantity: from.quantity - quantity });
    touched.add(key).add(there);
  }
  const changed = [...touched].map((key) => stacks.get(key)!);
  const storages = make && [...collection.storages, { name: make.name, type: make.type, set_code: null }];
  return patched(collection, {
    file: collection.file, complete: true, previous_revision: collection.revision, revision: collection.revision,
    changed: changed.filter(({ quantity }) => quantity > 0), removed: changed.filter(({ quantity }) => quantity <= 0).map(({ key }) => key),
    ...(storages && { storages }),
  } as unknown as Schemas["CollectionChange"]);
}

/** How many copies these cards have, by the key of the stack. */
function amountsOf(collection: Collection, cards: ReadonlySet<number>): Map<string, number> {
  const amounts = new Map<string, number>();
  collection.entries.card_id.forEach((card, stack) => {
    if (cards.has(card)) amounts.set(keyOf(collection, stack), (amounts.get(keyOf(collection, stack)) ?? 0) + collection.entries.quantity[stack]!);
  });
  return amounts;
}

/** Whether `change` does to what is loaded just what these moves do. News does not say whose change it is. */
export function isJust(loaded: Collection, change: Schemas["CollectionChange"], moves: readonly Where[]): boolean {
  const [one, other] = [patched(loaded, change), movedHere(loaded, moves)];
  if (!one || !other) return false;
  const cards = new Set([...moves.map(({ key }) => key), ...change.removed, ...change.changed.map(({ key }) => key)].map(cardOfKey));
  const [there, here] = [amountsOf(one, cards), amountsOf(other, cards)];
  return there.size === here.size && [...there].every(([key, copies]) => here.get(key) === copies);
}

/** One move that is not answered yet, with what it moves. */
interface Waiting {
  batch: Batch;
  done: number;
}
/** What one page still waits for, the oldest first: only that one can have been sent. */
interface Mover {
  waiting: readonly Waiting[];
  /** Of the oldest one so many moves are in what is loaded already: the news of an own change often comes before its answer. */
  heard: number;
}
/**
 * Shared by all pages of the tab, also those that were left: what is shown is what is loaded with every move on it that
 * is not saved yet. With a layer for each page the lower ones could not be taken off again, and their moves counted twice.
 */
const movers = new Set<Mover>();
/** By the file: without and with those moves. */
const shown = new Map<string, { before: Collection; now: Collection }>();
const tops = new Map<string, OnTop>();
/** What each batch moves, kept while the batch is: one that left the queue without an answer comes back when tried again. */
const moving = new WeakMap<Batch, { wheres: readonly Where[]; made: number }>();
/** In the order they were made, over all pages. */
let made = 0;

const waitingFor = (file: string) => [...movers].flatMap((mover) => mover.waiting.map((one, at) => ({ ...one, done: Math.max(one.done, at === 0 ? mover.heard : 0), ...moving.get(one.batch)! }))).filter(({ batch }) => batch.file === file).toSorted((a, b) => a.made - b.made);

function on(client: QueryClient, file: string): void {
  const before = client.getQueryData<Collection>(collectionKey(file));
  const all = waitingFor(file);
  if (!before || all.length === 0) return;
  // All that wait are put in together. If more than one makes a storage, only the kind of the others is not shown yet.
  const [first] = all.filter((one) => one.done === 0 && one.batch.newStorage);
  const next = movedHere(before, all.flatMap((one) => one.wheres.slice(one.done)), first?.batch.newStorage);
  if (next) shown.set(file, { before, now: client.setQueryData<Collection>(collectionKey(file), next)! }); // not `next` itself: equal parts are kept
}

function off(client: QueryClient, file: string): void {
  const old = shown.get(file);
  shown.delete(file);
  if (old && client.getQueryData(collectionKey(file)) === old.now) client.setQueryData(collectionKey(file), old.before);
}

function listen(client: QueryClient, file: string): void {
  if (tops.has(file)) return;
  const top: OnTop = {
    file,
    off: (change) => {
      off(client, file);
      const loaded = client.getQueryData<Collection>(collectionKey(file));
      if (!loaded) return;
      for (const mover of movers) {
        const [first] = mover.waiting;
        if (!first || first.batch.file !== file || mover.heard > first.done) continue;
        const upTo = first.done + MOST_AT_ONCE;
        if (!isJust(loaded, change, moving.get(first.batch)!.wheres.slice(first.done, upTo))) continue;
        mover.heard = upTo;
        return;
      }
    },
    on: () => on(client, file),
  };
  tops.set(file, top);
  showOnTop(top);
}

/**
 * Moves copies. The page shows them at their new place at once, and puts them back if the server says no; then
 * the note says so: `<NotSavedNote change={move} />` belongs on the page, not into the window that closes.
 * Several moves may follow each other faster than they are saved: they wait for each other.
 */
export function useMove() {
  const client = useQueryClient();
  const preferences = usePreferences();
  const remember = useRememberChoice();
  const mover = useRef<Mover>({ waiting: [], heard: 0 });
  /** Somebody else may have changed the collection meanwhile; then only loading it takes a refused move back for certain. */
  const refused = useRef(new Set<string>());
  const { add, ...change } = useBatches({
    answered: (file) => off(client, file),
    settled: (left, { file }, isSaved) => {
      off(client, file);
      if (!isSaved) refused.current.add(file);
      const own = mover.current;
      own.waiting = left.map(({ batch, done }) => ({ batch, done }));
      own.heard = 0;
      if (own.waiting.length === 0) movers.delete(own);
      else {
        movers.add(own); // a change that was tried again brings its job back
        for (const { batch } of own.waiting) listen(client, batch.file);
      }
      on(client, file);
      const top = tops.get(file);
      if (top && waitingFor(file).length === 0) {
        nothingOnTop(top);
        tops.delete(file);
      }
      if (!left.some(({ batch }) => batch.file === file) && refused.current.delete(file)) void reload(client, { queryKey: collectionKey(file) });
    },
  });
  const place = (library: Library, places: readonly Place[], text?: string, make?: Move["make"], after?: Pick<Batch, "onDone" | "onRefusal">) => {
    const { collection } = library;
    const asked = places.filter(({ stack, to, position = null }) => (library.storages[library.stacks.storage[stack]!]?.name ?? null) !== to || library.stacks.position[stack] !== position);
    if (asked.length === 0 || !collection) return;
    const { file } = collection;
    // The next press can come before the page has drawn the last one: what counts is what is left after that.
    const now = client.getQueryData<Collection>(collectionKey(file)) ?? collection;
    const numbers = now === collection ? undefined : amountsOf(now, new Set(asked.map(({ stack }) => collection.entries.card_id[stack]!)));
    const leftOf = (stack: number) => (numbers ? numbers.get(keyOf(collection, stack)) ?? 0 : library.stacks.quantity[stack]!);
    const left = asked.map((one) => ({ ...one, copies: Math.min(one.copies ?? Infinity, leftOf(one.stack)) })).filter(({ copies }) => copies > 0);
    if (left.length === 0) return;
    const to = left[0]!.to;
    const count = left.reduce((sum, { copies }) => sum + copies, 0);
    const all = counted(count, "copy");
    const moves = left.map(({ stack, ...where }): Where => ({ key: keyOf(collection, stack), ...where }));
    const batch: Batch = {
      file,
      operations: moveOperations(library, left, leftOf),
      text: text ?? (to === null ? `Took ${all} out of storage` : `Moved ${all} to ${to}`),
      same: sameMove(library, left, count),
      cards: cardsIn(library, left.map(({ stack }) => stack)),
      ...(make && { newStorage: { ...make, description: "", layout_type: "none", dividers: [] } }),
      onDone: () => {
        if (to !== null) remember({ recent_storages: withStorage(preferences, to) });
        after?.onDone?.();
      },
      ...(after?.onRefusal && { onRefusal: after.onRefusal }),
    };
    off(client, file);
    moving.set(batch, { wheres: moves, made: made++ });
    mover.current.waiting = [...mover.current.waiting, { batch, done: 0 }];
    movers.add(mover.current);
    listen(client, file);
    on(client, file);
    add(batch);
  };
  return {
    ...change,
    /** Each of these copies to its own place, as one step. */
    place,
    /** Stacks to one storage, whole or `copiesOf` each. Those that are there already keep their place in it. */
    move: (library: Library, stacks: readonly number[], { to, make }: Target, copiesOf?: (stack: number) => number, after?: Pick<Batch, "onDone" | "onRefusal">) =>
      place(library, toMove(library, stacks, to).map((stack) => ({ stack, to, ...(copiesOf && { copies: copiesOf(stack) }) })), undefined, make && to !== null ? { name: to, type: make } : undefined, after),
  };
}
