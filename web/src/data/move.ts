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
export const MOST_AT_ONCE = 1000;

export const copiesIn = (library: Library, stacks: readonly number[]): number => stacks.reduce((sum, stack) => sum + library.stacks.quantity[stack]!, 0);

/** Copies that are there already stay as they are, with their place in it. */
export function toMove(library: Library, stacks: readonly number[], storage: string | null): number[] {
  return stacks.filter((stack) => (library.storages[library.stacks.storage[stack]!]?.name ?? null) !== storage);
}

export const moveOperations = (library: Library, stacks: readonly number[], storage: string | null): Schemas["BatchRequest"]["operations"] =>
  stacks.map((stack) => ({ op: "move", entry: entryOf(library, stack), to_storage: storage, quantity: library.stacks.quantity[stack]! }));

export interface Target {
  /** Null: out of every storage. */
  to: string | null;
  /** The storage does not exist yet. It is made in the same step, and goes with its undo. */
  make?: "Binder" | "Box";
}
interface Move extends Target {
  library: Library;
  stacks: number[];
}

const euros = (cents: number | null | undefined) => (cents === null || cents === undefined ? null : cents / 100);

/** The collection as it will be, shown until the server has answered. Copies that are equal there become one stack. */
export function movedHere(collection: Collection, stacks: ReadonlySet<string>, { to, make }: Target): Collection | undefined {
  const { entries } = collection;
  const changed = new Map<string, Schemas["CollectionStack"]>();
  const removed: string[] = [];
  const keyThere = (stack: number, storage: string | null, position: string | null) => {
    const at = entries.storage[stack] ?? null;
    const end = `${at === null ? "" : collection.storages[at]!.name}|${entries.position[stack] ?? ""}`;
    return `${keyOf(collection, stack).slice(0, -end.length)}${storage ?? ""}|${position ?? ""}`;
  };
  const add = (stack: number, storage: string | null, position: string | null) => {
    const key = keyThere(stack, storage, position);
    const before = changed.get(key);
    changed.set(key, {
      key, card_id: entries.card_id[stack]!, name: collection.names[entries.card_id[stack]!] ?? "", variant_id: entries.variant_id[stack]!,
      set_code: entries.set_code[stack]!, rarity: collection.rarities[entries.rarity[stack]!]!, image_id: entries.image_id[stack] ?? null,
      quantity: (before?.quantity ?? 0) + entries.quantity[stack]!, condition: collection.conditions[entries.condition[stack]!]!,
      language: collection.languages[entries.language[stack]!]!, first_edition: entries.first_edition[stack]!, storage_location: storage, storage_position: position,
      purchase_price: before?.purchase_price ?? euros(entries.paid_cents[stack]), purchase_date: before?.purchase_date ?? entries.bought[stack] ?? null,
      scanned_at: before?.scanned_at ?? entries.added[stack] ?? null,
    } as Schemas["CollectionStack"]);
  };
  const there = new Map(entries.card_id.map((_, stack) => [keyOf(collection, stack), stack]));
  for (const [key, stack] of there) {
    if (!stacks.has(key)) continue;
    const same = there.get(keyThere(stack, to, null));
    if (same !== undefined && !changed.has(keyThere(stack, to, null))) add(same, to, null);
    add(stack, to, null);
    removed.push(key);
  }
  const storages = make && to !== null ? [...collection.storages, { name: to, type: make, set_code: null }] : undefined;
  return patched(collection, {
    file: collection.file, complete: true, previous_revision: collection.revision, revision: collection.revision, changed: [...changed.values()], removed,
    ...(storages && { storages }),
  } as unknown as Schemas["CollectionChange"]);
}

/**
 * Moves whole stacks. The page shows them at their new place at once, and puts them back if the server says no; then
 * the note says so: `<NotSavedNote change={move} />` belongs on the page, not into the window that closes.
 */
export function useMove(file: string | undefined) {
  const client = useQueryClient();
  const preferences = usePreferences();
  const remember = useRememberChoice();
  const shown = useRef<{ before: Collection; now: Collection }>(undefined);
  const queryKey = collectionKey(file ?? "");
  const change = useCollectionChange<Move>({
    send: ({ library, stacks, to, make }, once) =>
      takeChange(take(api.POST("/api/v1/collections/{filename}/batch", {
        params: { path: { filename: file ?? "" }, query: { response: "summary" } },
        body: {
          operations: moveOperations(library, stacks, to),
          description: `Move ${counted(copiesIn(library, stacks), "copy")} to ${to ?? "no storage"}`,
          ...(make && to !== null && { new_storage: { name: to, type: make, description: "", layout_type: "none" as const, dividers: [] } }),
        },
        headers: once,
      }))),
    onSaved: (saved, { library, stacks, to }) => {
      shown.current = undefined;
      const count = copiesIn(library, stacks);
      if (to !== null) remember({ recent_storages: withStorage(preferences, to) });
      sayDone(client, to === null ? `Took ${counted(count, "copy")} out of storage` : `Moved ${counted(count, "copy")} to ${to}`, saved, { kind: "moved", count, all: (all) => `Moved ${counted(all, "copy")}` });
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
  return {
    ...change,
    move: (library: Library, stacks: readonly number[], target: Target) => {
      const left = toMove(library, stacks, target.to);
      if (left.length === 0 || busy) return;
      run({ library, stacks: left, ...target });
      const before = client.getQueryData<Collection>(queryKey);
      if (!before || before !== library.collection) return; // the stacks may be others now: wait for the answer
      const now = movedHere(before, new Set(left.map((stack) => keyOf(before, stack))), target);
      if (!now) return;
      shown.current = { before, now };
      client.setQueryData(queryKey, now);
    },
  };
}
