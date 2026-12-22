import { useQueryClient } from "@tanstack/react-query";
import { useRef } from "react";

import { api, take } from "../api/client";
import type { components } from "../api/schema";
import { counted } from "../ui/Figures";
import { keyOf, patched, takeChange, useCollectionChange } from "./collectionChange";
import { collectionKey } from "./keys";
import { entryOf, type Library } from "./library";
import { usePreferences, useRememberChoice, withStorage } from "./preferences";
import { reload } from "./refresh";
import { sayDone } from "./undo";

type Schemas = components["schemas"];
type Collection = Schemas["CompactCollection"];
/** The server takes this many in one change, and one change is one Undo. */
export const MOST_AT_ONCE = 10_000;

export const copiesIn = (library: Library, stacks: readonly number[]): number => stacks.reduce((sum, stack) => sum + library.stacks.quantity[stack]!, 0);

/** Copies that are there already stay as they are, with their place in it. */
export function toMove(library: Library, stacks: readonly number[], storage: string | null): number[] {
  return stacks.filter((stack) => (library.storages[library.stacks.storage[stack]!]?.name ?? null) !== storage);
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
  library: Library;
  places: Place[];
  /** What the message says, for one change and for several together. */
  text: string;
  make?: { name: string; type: "Binder" | "Box" };
}

const euros = (cents: number | null | undefined) => (cents === null || cents === undefined ? null : cents / 100);

/** The collection as it will be, shown until the server has answered. Copies that are equal there become one stack. */
export function movedHere(collection: Collection, moves: readonly { key: string; to: string | null; position?: string | null; copies?: number }[], make?: Move["make"]): Collection | undefined {
  const { entries } = collection;
  type Stack = Schemas["CollectionStack"];
  const stacks = new Map<string, Stack>();
  entries.card_id.forEach((_, stack) => {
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
  const storages = make && [...collection.storages, { ...make, set_code: null }];
  return patched(collection, {
    file: collection.file, complete: true, previous_revision: collection.revision, revision: collection.revision,
    changed: changed.filter(({ quantity }) => quantity > 0), removed: changed.filter(({ quantity }) => quantity <= 0).map(({ key }) => key),
    ...(storages && { storages }),
  } as unknown as Schemas["CollectionChange"]);
}

/**
 * Moves copies. The page shows them at their new place at once, and puts them back if the server says no; then
 * the note says so: `<NotSavedNote change={move} />` belongs on the page, not into the window that closes.
 */
export function useMove(file: string | undefined) {
  const client = useQueryClient();
  const preferences = usePreferences();
  const remember = useRememberChoice();
  const shown = useRef<{ before: Collection; now: Collection }>(undefined);
  const queryKey = collectionKey(file ?? "");
  const count = ({ library, places }: Move) => places.reduce((sum, place) => sum + amount(library, place), 0);
  const change = useCollectionChange<Move>({
    send: ({ library, places, text, make }, once) =>
      takeChange(take(api.POST("/api/v1/collections/{filename}/batch", {
        params: { path: { filename: file ?? "" }, query: { response: "summary" } },
        body: {
          operations: moveOperations(library, places),
          description: text,
          ...(make && { new_storage: { ...make, description: "", layout_type: "none" as const, dividers: [] } }),
        },
        headers: once,
      }))),
    onSaved: (saved, move) => {
      shown.current = undefined;
      const { to } = move.places[0]!;
      if (to !== null) remember({ recent_storages: withStorage(preferences, to) });
      sayDone(client, move.text, saved, { kind: "moved", count: count(move), all: (all) => `Moved ${counted(all, "copy")}` });
    },
    onNotSaved: () => {
      const old = shown.current;
      shown.current = undefined;
      if (!old) return;
      if (client.getQueryData(queryKey) === old.now) client.setQueryData(queryKey, old.before);
      void reload(client, { queryKey });
    },
  });
  const { run, busy } = change;
  const place = (library: Library, places: readonly Place[], text?: string, make?: Move["make"]) => {
    const left = places.filter(({ stack, to, position = null }) => (library.storages[library.stacks.storage[stack]!]?.name ?? null) !== to || library.stacks.position[stack] !== position);
    if (left.length === 0 || busy) return;
    const to = left[0]!.to;
    const all = counted(left.reduce((sum, one) => sum + amount(library, one), 0), "copy");
    run({ library, places: left, text: text ?? (to === null ? `Took ${all} out of storage` : `Moved ${all} to ${to}`), ...(make && { make }) });
    const before = client.getQueryData<Collection>(queryKey);
    if (!before || before !== library.collection) return; // the stacks may be others now: wait for the answer
    const now = movedHere(before, left.map(({ stack, ...where }) => ({ key: keyOf(before, stack), ...where })), make);
    if (!now) return;
    shown.current = { before, now };
    client.setQueryData(queryKey, now);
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
