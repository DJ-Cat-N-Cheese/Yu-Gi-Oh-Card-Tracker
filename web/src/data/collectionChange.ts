import type { QueryClient } from "@tanstack/react-query";

import type { components } from "../api/schema";
import { collectionKey } from "./keys";
import { type Once, useChange } from "./change";
import { savingNow } from "./lastUndo";
import { reload } from "./refresh";
import type { NotSaved } from "./tries";

type Schemas = components["schemas"];
export type CollectionChange = Schemas["CollectionChange"];
type Collection = Schemas["CompactCollection"];

/** What shows something of a collection, besides the collection itself. */
const DEPENDENT = ["collections", "decks", "purchases"] as const;

/** Names a stack in requests, as `key` in `CollectionStack`. */
export function keyOf({ entries, conditions, languages, storages }: Collection, stack: number): string {
  const storage = entries.storage[stack] ?? null;
  return [
    entries.card_id[stack],
    entries.variant_id[stack],
    conditions[entries.condition[stack]!],
    languages[entries.language[stack]!],
    entries.first_edition[stack] ? "1st" : "unl",
    storage === null ? "" : storages[storage]!.name,
    entries.position[stack] ?? "",
  ].join("|");
}

/** The card in the key of a stack. */
export const cardOfKey = (key: string): number => Number(key.slice(0, key.indexOf("|")));

function numberIn(words: string[], word: string): number {
  const at = words.indexOf(word);
  return at >= 0 ? at : words.push(word) - 1;
}

/** The collection after a change, or undefined if the change does not follow directly on what is loaded. */
export function patched(collection: Collection, change: CollectionChange): Collection | undefined {
  if (!change.complete || change.previous_revision !== collection.revision) return undefined;
  const { entries } = collection;
  const next = new Map(change.changed.map((stack) => [stack.key, stack]));
  const removed = new Set(change.removed);
  const rarities = [...collection.rarities];
  const conditions = [...collection.conditions];
  const languages = [...collection.languages];
  const names = { ...collection.names };

  const storages: Collection["storages"] = change.storages
    ? change.storages.map(({ name, type, set_code }) => ({ name, type, set_code: set_code ?? null }))
    : [...collection.storages];
  const storageNumber = (name: string): number => {
    const at = storages.findIndex((storage) => storage.name === name);
    return at >= 0 ? at : storages.push({ name, type: "", set_code: null }) - 1;
  };
  const row = (stack: Schemas["CollectionStack"]) => ({
    card_id: stack.card_id,
    variant_id: stack.variant_id,
    set_code: stack.set_code,
    rarity: numberIn(rarities, stack.rarity),
    image_id: stack.image_id ?? null,
    quantity: stack.quantity,
    condition: numberIn(conditions, stack.condition),
    language: numberIn(languages, stack.language),
    first_edition: stack.first_edition,
    storage: stack.storage_location ? storageNumber(stack.storage_location) : null,
    position: stack.storage_position ?? null,
    paid_cents: stack.purchase_price ? Math.round(stack.purchase_price * 100) : null,
    bought: stack.purchase_date ?? null,
    added: stack.scanned_at ?? null,
  });
  type Row = ReturnType<typeof row>;
  const columns = Object.keys(entries) as (keyof Row)[];
  // Only stacks of these cards can be meant. Of the others nothing is looked at: a large collection has thousands.
  const cards = new Set([...next.keys(), ...removed].map(cardOfKey));
  /** What stays by its number, what is new as a row. */
  const rows: (number | Row)[] = [];
  const seen = new Set<string>();
  entries.card_id.forEach((card, stack) => {
    if (!cards.has(card)) {
      rows.push(stack);
      return;
    }
    const key = keyOf(collection, stack);
    if (removed.has(key) || (seen.has(key) && next.has(key))) return; // the change adds up what the file lists twice
    seen.add(key);
    const now = next.get(key);
    rows.push(now ? row(now) : stack);
  });
  for (const stack of next.values()) if (!seen.has(stack.key)) rows.push(row(stack));
  const columnOf = (column: keyof Row) => {
    const before = entries[column] as Row[keyof Row][];
    return rows.map((one) => (typeof one === "number" ? before[one]! : one[column]));
  };
  const all = Object.fromEntries(columns.map((column) => [column, columnOf(column)])) as unknown as Collection["entries"];
  if (change.storages) {
    const numbers = new Map<number, number>();
    const numberOf = (old: number) => numbers.get(old) ?? numbers.set(old, storageNumber(collection.storages[old]!.name)).get(old)!;
    all.storage = rows.map((one) => (typeof one !== "number" ? one.storage : (entries.storage[one] ?? null) === null ? null : numberOf(entries.storage[one]!)));
  }
  for (const stack of change.changed) names[stack.card_id] = stack.name;
  return {
    ...collection,
    name: change.name ?? collection.name,
    revision: change.revision,
    rarities,
    conditions,
    languages,
    storages,
    names,
    entries: all,
  };
}

interface Known {
  steps: Set<string>;
  at: string;
  heard: Set<string>;
  /** The last change could not be put in: this ends when it is loaded. */
  loading?: Promise<void> | undefined;
}
/**
 * Of each collection: the steps it has taken since it was loaded, as "from>to", where the last one led, and all that
 * were ever heard of.
 */
const taken = new WeakMap<QueryClient, Map<string, Known>>();

/** What a page shows on top of what is loaded until its own changes are answered. It has to be off while a change is put in. */
export interface OnTop {
  file: string;
  off: (change: CollectionChange) => void;
  on: () => void;
}
const onTop = new Set<OnTop>();
export const showOnTop = (top: OnTop): void => void onTop.add(top);
export const nothingOnTop = (top: OnTop): void => void onTop.delete(top);

/**
 * Brings what is loaded to the state after `change`, whoever made it. The same change may arrive twice, as the answer
 * and as news, and the second time others may already have come after it.
 *
 * A revision stands for the content. After a change back, a late answer therefore seems to follow on what is loaded
 * once more. Only the server knows whether it is that or the same change made again, so the collection is loaded.
 */
export function takeCollectionChange(client: QueryClient, change: CollectionChange): void {
  const tops = [...onTop].filter(({ file }) => file === change.file);
  for (const top of tops.toReversed()) top.off(change);
  putIn(client, change);
  for (const top of tops) top.on();
}

function putIn(client: QueryClient, change: CollectionChange): void {
  const queryKey = collectionKey(change.file);
  const loaded = client.getQueryState<Collection>(queryKey);
  const files = taken.get(client) ?? new Map<string, Known>();
  taken.set(client, files);
  const known: Known = files.get(change.file) ?? { steps: new Set<string>(), at: "", heard: new Set<string>() };
  files.set(change.file, known);
  const step = `${change.previous_revision}>${change.revision}`;
  const again = known.heard.has(step);
  known.heard.add(step);
  known.loading = undefined;
  if (loaded && loaded.data?.revision !== change.revision) {
    if (known.at !== loaded.data?.revision) known.steps.clear(); // it was loaded anew
    const follows = loaded.data?.revision === change.previous_revision;
    // An answer on its way may be from before the change.
    const next = loaded.data && loaded.fetchStatus === "idle" && !(follows && again) ? patched(loaded.data, change) : undefined;
    if (next) {
      client.setQueryData(queryKey, next);
      known.steps.add(step);
      known.at = change.revision;
    } else if (follows || !known.steps.has(step)) known.loading = reload(client, { queryKey });
  }
  void refreshAround(client);
  // Scans are linked to stacks by key: a stack that moved took its scans along.
  if (!change.complete || change.removed.length > 0) void reload(client, { queryKey: ["images"] });
}

/**
 * Right after an answer was put in: what is loaded may still be from before it, or become so again when a load that is under way
 * arrives. Then this ends once that is over. Undefined: the answer is in what is loaded, and stays.
 */
export function untilLoaded(client: QueryClient, file: string): Promise<void> | undefined {
  const queryKey = collectionKey(file);
  return taken.get(client)?.get(file)?.loading ?? (client.getQueryState(queryKey)?.fetchStatus === "fetching" ? reload(client, { queryKey }) : undefined);
}

/** Own changes that hold the news until their answer is here, and the news that came meanwhile. */
let asking = 0;
let held: { client: QueryClient; change: CollectionChange }[] = [];

/** `takeCollectionChange` for news. It waits while a change asks for that, see `countsOnTop`. */
export function takeCollectionNews(client: QueryClient, change: CollectionChange): void {
  if (asking > 0) held.push({ client, change });
  else takeCollectionChange(client, change);
}

/** The answer to an own change. What others changed before it comes first, or the answer would not follow on what is loaded. */
export function takeCollectionAnswer(client: QueryClient, change: CollectionChange): void {
  const ofFile = held.filter((one) => one.client === client && one.change.file === change.file);
  const own = ofFile.findIndex((one) => one.change.revision === change.revision && one.change.previous_revision === change.previous_revision);
  const before = own < 0 ? ofFile : ofFile.slice(0, own);
  held = held.filter((one) => !before.includes(one) && one !== ofFile[own]);
  for (const one of before) takeCollectionChange(client, one.change);
  takeCollectionChange(client, change);
}

/** Holds the news until the answer is here, also if there is none in the end. */
export async function holdingNews<Output>(answer: Promise<Output>): Promise<Output> {
  asking++;
  try {
    return await answer;
  } finally {
    // After `apply` and `onSaved`.
    setTimeout(() => {
      asking--;
      if (asking > 0) return;
      const now = held;
      held = [];
      for (const { client, change } of now) takeCollectionChange(client, change);
    });
  }
}

/** Lists and counts that the server makes from collections. The collections themselves are patched. */
export function refreshAround(client: QueryClient): Promise<void> {
  const areas = new Set<string>([...DEPENDENT, "history"]);
  return reload(client, { predicate: ({ queryKey: [area, , part] }) => areas.has(area) && part !== "compact" });
}

/**
 * `useChange` for the cards, stacks and storages of a collection. Ask for the short answer:
 *
 *     const change = useCollectionChange({
 *       send: (body: EntryEdit, once) => takeChange(api.PATCH("/api/v1/collections/{filename}/entries",
 *         { params: { path: { filename }, query: { response: "summary" } }, body, headers: once })),
 *     });
 */
export function useCollectionChange<Input>(options: {
  send: (input: Input, once: Once) => Promise<CollectionChange>;
  onSaved?: (change: CollectionChange | undefined, input: Input) => void;
  onNotSaved?: (problem: NotSaved, input: Input) => void;
  /**
   * The page adds what is on its way to the number that is loaded, until the answer. The server sends an own change as news
   * too, often before the answer, and then it would count twice. So the news waits for the answer. Everywhere else it
   * shows at once, also what another device does while an own change waits.
   */
  countsOnTop?: boolean;
}) {
  return useChange<Input, CollectionChange>({
    ...options,
    send: (input, once) => {
      const answer = savingNow(options.send(input, once));
      return options.countsOnTop ? holdingNews(answer) : answer;
    },
    refreshes: DEPENDENT,
    apply: takeCollectionAnswer,
  });
}

/** With `response: "summary"` the server always answers with the change; the schema also knows the long answers. */
export async function takeChange(answer: Promise<object>): Promise<CollectionChange> {
  return (await answer) as CollectionChange;
}
