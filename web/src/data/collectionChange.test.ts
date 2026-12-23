import { QueryClient } from "@tanstack/react-query";
import { expect, test } from "vitest";

import type { components } from "../api/schema";
import { collectionKey } from "./keys";
import { type CollectionChange, holdingNews, patched, takeCollectionAnswer, takeCollectionChange, takeCollectionNews } from "./collectionChange";

type Schemas = components["schemas"];
type Compact = Schemas["CompactCollection"];
type Stack = Schemas["CollectionStack"];

const stack = (card: number, more: Partial<Stack> = {}): Stack => {
  const one = {
    card_id: card, name: `Card ${card}`, variant_id: `v${card}`, set_code: `AAA-EN${card}`, rarity: "Common", image_id: card,
    condition: "Near Mint", language: "EN", first_edition: false, storage_location: null, storage_position: null,
    quantity: 1, purchase_price: null, purchase_date: null, scanned_at: null, ...more,
  };
  const key = [card, one.variant_id, one.condition, one.language, one.first_edition ? "1st" : "unl", one.storage_location ?? "", one.storage_position ?? ""].join("|");
  return { ...one, key };
};

const number = (words: string[], word: string) => (words.includes(word) ? words.indexOf(word) : words.push(word) - 1);

/** What the server would send for these stacks. */
function compact(stacks: Stack[], revision: string, defined: string[] = ["Box"]): Compact {
  const [rarities, conditions, languages, storages] = [["Rare"], ["Near Mint", "Played"], [] as string[], [...defined]];
  const column = <T>(read: (stack: Stack) => T) => stacks.map(read);
  const entries = {
    card_id: column((one) => one.card_id), variant_id: column((one) => one.variant_id), set_code: column((one) => one.set_code),
    rarity: column((one) => number(rarities, one.rarity)), image_id: column((one) => one.image_id ?? null), quantity: column((one) => one.quantity),
    condition: column((one) => number(conditions, one.condition)), language: column((one) => number(languages, one.language)),
    first_edition: column((one) => one.first_edition),
    storage: column((one) => (one.storage_location ? number(storages, one.storage_location) : null)),
    position: column((one) => one.storage_position ?? null),
    paid_cents: column((one) => (one.purchase_price ? Math.round(one.purchase_price * 100) : null)),
    bought: column((one) => one.purchase_date ?? null), added: column((one) => one.scanned_at ?? null),
  };
  return {
    file: "Test.json", name: "Test", revision, rarities, conditions, languages, entries,
    storages: storages.map((name) => ({ name, type: defined.includes(name) ? "Box" : "", set_code: null })),
    names: Object.fromEntries(stacks.map((one) => [one.card_id, one.name])),
  };
}

/** The stacks in words, whatever the order and the numbers of the words. */
function meaning({ entries, rarities, conditions, languages, storages, names }: Compact): string[] {
  return entries.card_id
    .map((card, at) => {
      const storage = entries.storage[at] ?? null;
      const words = [rarities[entries.rarity[at]!], conditions[entries.condition[at]!], languages[entries.language[at]!], storage === null ? null : storages[storage]];
      const { rarity: _r, condition: _c, language: _l, storage: _s, ...plain } = entries;
      return JSON.stringify([names[card], ...words, ...Object.values(plain).map((values) => values[at])]);
    })
    .toSorted();
}

const change = (from: string, to: string, more: Partial<CollectionChange>): CollectionChange => ({
  file: "Test.json", previous_revision: from, revision: to, complete: true, changed: [], removed: [], ...more,
});

test("gives what the server would send, after any row of changes", () => {
  let seed = 7;
  const pick = <T>(from: readonly T[]): T => from[(seed = (seed * 48271) % 2147483647) % from.length]!;
  let stacks = new Map([1, 2, 3].map((card) => [stack(card).key, stack(card)]));
  let loaded = compact([...stacks.values()], "0");
  for (let step = 1; step <= 300; step++) {
    const next = new Map(stacks);
    const gone = stacks.size > 0 && pick([true, false]) ? pick([...stacks.keys()]) : undefined;
    if (gone !== undefined) next.delete(gone);
    const one = stack(pick([1, 2, 3, 4, 5, 6]), {
      condition: pick(["Near Mint", "Played", "Good"]), language: pick(["EN", "de", "JP"]), first_edition: pick([true, false]),
      storage_location: pick([null, "Box", "Old Box"]), storage_position: pick([null, "3"]), quantity: pick([1, 2, 9]), purchase_price: pick([null, 1.15]),
    });
    next.set(one.key, one);
    const removed = [...stacks.keys()].filter((key) => !next.has(key));
    loaded = patched(loaded, change(String(step - 1), String(step), { changed: [one], removed }))!;
    stacks = next;
    expect(meaning(loaded)).toEqual(meaning(compact([...stacks.values()], String(step))));
  }
  expect(loaded.revision).toBe("300");
});

test("a stack that the file lists twice becomes the one the server adds it up to", () => {
  const twice = compact([stack(1), stack(2), stack(1)], "0");
  const after = patched(twice, change("0", "1", { changed: [stack(1, { quantity: 5 })] }))!;
  expect(after.entries.quantity).toEqual([5, 1]);
});

test("storages keep their copies when their list changes", () => {
  const before = compact([stack(1, { storage_location: "Box" })], "0", ["Album", "Box"]);
  const box = { name: "Box", type: "Box" } as Schemas["StorageDefinition"];
  const after = patched(before, change("0", "1", { storages: [box], name: "New name" }))!;
  expect([after.name, after.storages[after.entries.storage[0]!]!.name, after.storages.length]).toEqual(["New name", "Box", 1]);
});

test("only a change that follows directly is applied; otherwise the collection is loaded again", () => {
  const before = compact([stack(1)], "5");
  expect(patched(before, change("4", "6", {}))).toBeUndefined();
  expect(patched(before, change("5", "6", { complete: false }))).toBeUndefined();

  const client = new QueryClient();
  const key = collectionKey("Test.json");
  const stale = () => client.getQueryState(key)?.isInvalidated;
  client.setQueryData(key, before);
  const next = change("5", "6", { changed: [stack(2)] });
  takeCollectionChange(client, next);
  takeCollectionChange(client, next); // the answer to the own change, and the same as news
  expect([client.getQueryData<Compact>(key)?.entries.card_id, stale()]).toEqual([[1, 2], false]);
});

test("a change that was missed makes the collection load again", async () => {
  const client = new QueryClient();
  const key = collectionKey("Test.json");
  client.setQueryData(key, compact([stack(1)], "5"));
  takeCollectionChange(client, change("8", "9", { changed: [stack(2)] }));
  await new Promise((done) => setTimeout(done));
  expect(client.getQueryState(key)?.isInvalidated).toBe(true);
});

test("the answer to the own change may come after the news of later ones", async () => {
  const client = new QueryClient();
  const key = collectionKey("Test.json");
  client.setQueryData(key, compact([stack(1)], "5"));
  const own = change("5", "6", { changed: [stack(2)] });
  takeCollectionChange(client, own); // as news
  takeCollectionChange(client, change("6", "7", { changed: [stack(3)] }));
  takeCollectionChange(client, own); // as the answer
  await new Promise((done) => setTimeout(done));
  expect([client.getQueryData<Compact>(key)?.entries.card_id, client.getQueryState(key)?.isInvalidated]).toEqual([[1, 2, 3], false]);
});

test.each(["heard before", "loaded before"])("a late answer after a change back does not count twice (%s)", async (order) => {
  const client = new QueryClient();
  const key = collectionKey("Test.json");
  const first = compact([stack(1, { quantity: 2 })], "2");
  client.setQueryData(key, first);
  const own = change("2", "3", { changed: [stack(1, { quantity: 3 })] });
  takeCollectionChange(client, own); // as news
  if (order === "heard before") takeCollectionChange(client, change("3", "2", { changed: [stack(1, { quantity: 2 })] }));
  else client.setQueryData(key, first);
  takeCollectionChange(client, own); // as the answer
  await new Promise((done) => setTimeout(done));
  expect([client.getQueryData<Compact>(key)?.entries.quantity, client.getQueryState(key)?.isInvalidated]).toEqual([[2], true]);
});

test("news waits for the answer to an own change, and also comes if there is none", async () => {
  const client = new QueryClient();
  const key = collectionKey("Test.json");
  const cards = () => client.getQueryData<Compact>(key)?.entries.card_id;
  client.setQueryData(key, compact([stack(1)], "5"));
  const own = change("5", "6", { changed: [stack(2)] });
  const asked = holdingNews(new Promise<CollectionChange>((done) => { setTimeout(() => done(own), 5); }));
  takeCollectionNews(client, own);
  takeCollectionNews(client, change("6", "7", { changed: [stack(3)] })); // another device
  expect(cards()).toEqual([1]);
  takeCollectionAnswer(client, await asked);
  expect(cards()).toEqual([1, 2]);
  await new Promise((done) => setTimeout(done, 5));
  expect([cards(), client.getQueryState(key)?.isInvalidated]).toEqual([[1, 2, 3], false]);

  const lost = holdingNews(Promise.reject<CollectionChange>(new Error("lost")));
  takeCollectionNews(client, change("7", "8", { changed: [stack(4)] }));
  await expect(lost).rejects.toThrow("lost");
  await new Promise((done) => setTimeout(done, 5));
  expect(cards()).toEqual([1, 2, 3, 4]);
});

test("what another device changed before the own change comes in with its answer, and nothing is loaded again", async () => {
  const client = new QueryClient();
  const key = collectionKey("Test.json");
  client.setQueryData(key, compact([stack(1)], "5"));
  const own = change("6", "7", { changed: [stack(3)] });
  const asked = holdingNews(Promise.resolve(own));
  takeCollectionNews(client, change("5", "6", { changed: [stack(2)] })); // another device
  takeCollectionNews(client, own);
  takeCollectionAnswer(client, await asked);
  expect(client.getQueryData<Compact>(key)?.entries.card_id).toEqual([1, 2, 3]);
  await new Promise((done) => setTimeout(done, 5));
  expect([client.getQueryData<Compact>(key)?.entries.card_id, client.getQueryState(key)?.isInvalidated]).toEqual([[1, 2, 3], false]);
});
