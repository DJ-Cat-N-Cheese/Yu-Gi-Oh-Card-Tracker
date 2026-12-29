import type { components } from "../api/schema";

type Collection = components["schemas"]["CompactCollection"];

/** Puts new words into the list and says where a word stands. */
function numberIn(words: string[]): (word: string) => number {
  const numbers = new Map<string, number>();
  return (word) => {
    if (!numbers.has(word)) numbers.set(word, words.push(word) - 1);
    return numbers.get(word)!;
  };
}

/**
 * Several collections as one, for looking and counting. Nothing in it can be changed: a stack does not say which
 * collection it is from.
 */
export function together(collections: readonly Collection[]): Collection {
  const rarities: string[] = [];
  const conditions: string[] = [];
  const languages: string[] = [];
  const storages: Collection["storages"] = [];
  const names: Collection["names"] = {};
  const rows: Record<string, unknown[]> = {};
  const [rarity, condition, language] = [numberIn(rarities), numberIn(conditions), numberIn(languages)];
  const formerCodes: Record<string, string> = {};
  const storageOf = new Map<string, number>();
  for (const collection of collections) {
    const { entries } = collection;
    Object.assign(names, collection.names);
    Object.assign(formerCodes, collection.former_codes);
    // Storages with the same name are one line in a filter.
    const storage = collection.storages.map((one) => {
      if (!storageOf.has(one.name)) storageOf.set(one.name, storages.push(one) - 1);
      return storageOf.get(one.name)!;
    });
    const now = {
      ...entries,
      rarity: entries.rarity.map((number) => rarity(collection.rarities[number]!)),
      condition: entries.condition.map((number) => condition(collection.conditions[number]!)),
      language: entries.language.map((number) => language(collection.languages[number]!)),
      storage: entries.storage.map((number) => (number === null ? null : storage[number]!)),
    };
    for (const [column, values] of Object.entries(now)) {
      const all = (rows[column] ??= []);
      for (const value of values) all.push(value);
    }
  }
  return {
    file: "", name: "All collections", revision: collections.map(({ file, revision }) => `${file} ${revision}`).join("|"),
    rarities, conditions, languages, storages, names, former_codes: formerCodes, entries: rows as unknown as Collection["entries"],
  };
}
