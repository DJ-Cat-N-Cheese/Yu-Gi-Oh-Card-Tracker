import { useQueryClient } from "@tanstack/react-query";
import { useRef } from "react";

import type { components } from "../api/schema";
import { counted } from "../ui/Figures";
import { type Batch, useBatches } from "./batches";
import { cardOfKey, keyOf, patched } from "./collectionChange";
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

const amount = (library: Library, { stack, copies }: Place): number => Math.min(copies ?? Infinity, library.stacks.quantity[stack]!);

export const moveOperations = (library: Library, places: readonly Place[]): Schemas["BatchRequest"]["operations"] =>
  places.map((place) => ({ op: "move", entry: entryOf(library, place.stack), to_storage: place.to, to_position: place.position ?? null, quantity: amount(library, place) }));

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

/**
 * Moves copies. The page shows them at their new place at once, and puts them back if the server says no; then
 * the note says so: `<NotSavedNote change={move} />` belongs on the page, not into the window that closes.
 * Several moves may follow each other faster than they are saved: they wait for each other.
 */
export function useMove() {
  const client = useQueryClient();
  const preferences = usePreferences();
  const remember = useRememberChoice();
  const wheres = useRef(new WeakMap<Batch, Where[]>());
  /** Without and with the moves that are not saved yet. */
  const shown = useRef<{ before: Collection; now: Collection }>(undefined);

  const show = (file: string, moves: readonly Where[], make?: Move["make"]) => {
    const before = client.getQueryData<Collection>(collectionKey(file));
    const next = before && movedHere(before, moves, make);
    if (!next) return;
    const now = client.setQueryData<Collection>(collectionKey(file), next)!; // not `next` itself: equal parts are kept
    shown.current = { before: shown.current?.now === before ? shown.current.before : before, now };
  };
  /** Somebody else may have changed the collection meanwhile; then only loading it takes a refused move back for certain. */
  const refused = useRef(new Set<string>());
  const hide = (file: string) => {
    const old = shown.current;
    shown.current = undefined;
    if (old && client.getQueryData(collectionKey(file)) === old.now) client.setQueryData(collectionKey(file), old.before);
  };
  const { add, ...change } = useBatches({
    answered: hide,
    settled: (left, { file }, isSaved) => {
      if (!isSaved) {
        hide(file);
        refused.current.add(file);
      }
      const own = left.filter(({ batch }) => batch.file === file);
      // All that wait are put in together. If more than one makes a storage, only the kind of the others is not shown yet.
      const all = own.flatMap(({ batch, done }) => wheres.current.get(batch)!.slice(done));
      const [first] = own.filter(({ batch, done }) => done === 0 && batch.newStorage);
      if (own.length > 0) show(file, all, first?.batch.newStorage);
      if (own.length === 0 && refused.current.delete(file)) void reload(client, { queryKey: collectionKey(file) });
    },
  });
  const place = (library: Library, places: readonly Place[], text?: string, make?: Move["make"]) => {
    const { collection } = library;
    const left = places.filter(({ stack, to, position = null }) => (library.storages[library.stacks.storage[stack]!]?.name ?? null) !== to || library.stacks.position[stack] !== position);
    if (left.length === 0 || !collection) return;
    const { file } = collection;
    const to = left[0]!.to;
    const count = left.reduce((sum, one) => sum + amount(library, one), 0);
    const all = counted(count, "copy");
    const moves = left.map(({ stack, ...where }): Where => ({ key: keyOf(collection, stack), ...where }));
    const batch: Batch = {
      file,
      operations: moveOperations(library, left),
      text: text ?? (to === null ? `Took ${all} out of storage` : `Moved ${all} to ${to}`),
      same: sameMove(library, left, count),
      cards: cardsIn(library, left.map(({ stack }) => stack)),
      ...(make && { newStorage: { ...make, description: "", layout_type: "none", dividers: [] } }),
      onDone: () => to !== null && remember({ recent_storages: withStorage(preferences, to) }),
    };
    wheres.current.set(batch, moves);
    // If the page shows an older state, its stacks may be others now: then wait for the answer.
    if (client.getQueryData(collectionKey(file)) === collection) show(file, moves, make);
    add(batch);
  };
  return {
    ...change,
    /** Each of these copies to its own place, as one step. */
    place,
    /** Whole stacks to one storage. Those that are there already keep their place in it. */
    move: (library: Library, stacks: readonly number[], { to, make }: Target) =>
      place(library, toMove(library, stacks, to).map((stack) => ({ stack, to })), undefined, make && to !== null ? { name: to, type: make } : undefined),
  };
}
