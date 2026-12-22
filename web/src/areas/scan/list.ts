import type { Library } from "../../data/library";
import { type PriceValue, type TotalValue, ValueSum } from "../../data/money";
import { filterOptions } from "../../data/query/filter";
import type { Item } from "../../data/scan";
import { fold } from "../../data/text";

/** Cards that are the same in everything the list shows, with the newest first. Each is still a card of its own. */
export interface Group {
  key: string;
  items: Item[];
}

const TRAITS = ["state", "question", "card_id", "set_code", "rarity", "image_id", "language", "first_edition", "condition", "storage", "position"] as const;

export function grouped(items: readonly Item[]): Group[] {
  const groups = new Map<string, Group>();
  for (const item of items) {
    // A card with an open question is never put together with another: nobody knows whether they are the same.
    const key = item.state === "ready" ? JSON.stringify(TRAITS.map((name) => item[name])) : item.id;
    const group = groups.get(key);
    if (group) group.items.push(item);
    else groups.set(key, { key, items: [item] });
  }
  return [...groups.values()];
}

export const ORDERS = {
  newest: "Newest first", oldest: "Oldest first", name: "Name, A to Z", name_down: "Name, Z to A", code: "Set code, A to Z", code_down: "Set code, Z to A",
  rarity: "Rarity, A to Z", rarity_down: "Rarity, Z to A", quantity: "Most copies", quantity_down: "Fewest copies",
} as const;
export type Order = keyof typeof ORDERS;
const isOrder = (name: string | null): name is Order => name !== null && Object.hasOwn(ORDERS, name);

const KEPT = "openyugi.scan-order";
/** The order of the address, else the one of last time. */
export function orderIn(address: string | null): Order {
  if (isOrder(address)) return address;
  try {
    const kept = localStorage.getItem(KEPT);
    return isOrder(kept) ? kept : "newest";
  } catch {
    return "newest";
  }
}
export function rememberOrder(order: Order): void {
  try {
    localStorage.setItem(KEPT, order);
  } catch {} // not remembered, which is no reason to interrupt anyone
}

/** The same filters, with the same names, as in the collection. */
export const FACETS = ["rarities", "sets", "kinds", "categories", "races", "attributes", "archetypes", "languages", "conditions", "storages"] as const;
export type Facet = (typeof FACETS)[number];
type Values = Record<Facet, readonly string[]>;

export interface ListQuestion {
  text: string;
  order: Order;
  uncertain: boolean;
  facets: Partial<Record<Facet, string>>;
}

export const setOf = (code: string | null): string | undefined => code?.split("-", 1)[0]?.toUpperCase() || undefined;
export const isUncertain = ({ state }: Item): boolean => state !== "ready" && state !== "saved";

/** What it is has to be clear first. */
export const canSayFrom = ({ state, question }: Item): boolean => state === "ready" || state === "saved" || question === "product";

const some = (value: string | null | undefined): string[] => (value ? [value] : []);

/** What a card has to be filtered by. What the catalog says is missing while it loads. */
export function facetsOf(item: Item, library: Library | undefined): Values {
  const card = (item.card_id === null ? undefined : library?.cardOf.get(item.card_id)) ?? -1;
  const { kind = [], categories = [], race = [], attribute = [], archetype = [] } = library?.cards ?? {};
  return {
    rarities: some(item.rarity), sets: some(setOf(item.set_code)), kinds: some(kind[card]), categories: categories[card] ?? [], races: some(race[card]),
    attributes: some(attribute[card]), archetypes: some(archetype[card]), languages: some(item.language), conditions: some(item.condition), storages: some(item.storage),
  };
}

export interface FacetOption {
  value: string;
  label: string;
  count: number;
}
/** The choices that these cards have, with the number of cards, in full words. */
export function optionsOf(items: readonly Item[], library: Library | undefined): Record<Facet, FacetOption[]> {
  const words = library && filterOptions(library);
  const all = items.map((item) => facetsOf(item, library));
  const options = (name: Facet): FacetOption[] => {
    const counts = new Map<string, number>();
    for (const values of all) for (const value of values[name]) counts.set(value, (counts.get(value) ?? 0) + 1);
    const label = (value: string): string =>
      (name === "sets" ? library?.sets.find(({ code }) => code === value)?.name : words?.[name].find((option) => option.value === value)?.label) ?? value;
    return [...counts].map(([value, count]) => ({ value, count, label: label(value) })).toSorted((a, b) => collator.compare(a.label, b.label));
  };
  return Object.fromEntries(FACETS.map((name) => [name, options(name)])) as Record<Facet, FacetOption[]>;
}

const collator = new Intl.Collator("en", { sensitivity: "base", numeric: true });
const last = "\uffff";

export function chosenItems(items: readonly Item[], { text, order, uncertain, facets }: ListQuestion, library?: Library, texts?: readonly (string | null)[]): Item[] {
  const words = fold(text).split(" ").filter(Boolean);
  const wanted = Object.entries(facets);
  const found = items.filter((item) => {
    const at = item.card_id === null ? undefined : library?.cardOf.get(item.card_id);
    const all = fold([item.name, item.set_code, item.rarity, item.storage, item.position].filter(Boolean).join(" "));
    const joined = all.replaceAll(" ", "");
    const printed = words.length > 0 && at !== undefined ? fold(texts?.[at] ?? "") : "";
    if (!words.every((word) => all.includes(word) || joined.includes(word) || printed.includes(word)) || (uncertain && !isUncertain(item))) return false;
    if (wanted.length === 0) return true;
    const own = facetsOf(item, library);
    return wanted.every(([name, value]) => own[name as Facet].includes(value));
  });
  if (order === "oldest") return found.toSorted((a, b) => a.order - b.order);
  const newest = found.toSorted((a, b) => b.order - a.order);
  if (order === "newest" || order === "quantity" || order === "quantity_down") return newest;
  const key: Record<"name" | "code" | "rarity", (item: Item) => string> = {
    name: (item) => item.name ?? last, code: (item) => item.set_code ?? last, rarity: (item) => item.rarity ?? last,
  };
  const down = order.endsWith("_down");
  const own = key[order.replace("_down", "") as keyof typeof key];
  return newest.toSorted((a, b) => {
    const [one, other] = [own(a), own(b)];
    if (one === last || other === last) return one === other ? 0 : one === last ? 1 : -1; // not known: at the end either way
    return down ? collator.compare(other, one) : collator.compare(one, other);
  });
}

/** What the page lists: equal cards together, in the chosen order. */
export function listed(items: readonly Item[], question: ListQuestion, library?: Library, texts?: readonly (string | null)[]): Group[] {
  const groups = grouped(chosenItems(items, question, library, texts));
  if (question.order !== "quantity" && question.order !== "quantity_down") return groups;
  const way = question.order === "quantity" ? -1 : 1;
  return groups.toSorted((a, b) => way * (a.items.length - b.items.length));
}

/** The cards that will be saved and what they are worth. Undefined while prices load. */
export function valueOf(items: readonly Item[], price: (item: Item) => PriceValue | undefined): TotalValue | undefined {
  const sum = new ValueSum();
  for (const item of items) {
    if (item.state !== "ready") continue;
    const found = price(item);
    if (!found) return undefined;
    sum.add(found.amount === null ? -1 : Math.round(found.amount * 100), found.state, 1);
  }
  return sum.value;
}

/** `now`, `4 s`, `3 min`, `2 h`, `5 days` */
export function ago(at: string, now: number): string {
  const seconds = Math.max(0, Math.round((now - Date.parse(at)) / 1000));
  if (seconds < 3) return "now";
  if (seconds < 60) return `${seconds} s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min`;
  if (seconds < 86_400) return `${Math.floor(seconds / 3600)} h`;
  const days = Math.floor(seconds / 86_400);
  return days === 1 ? "1 day" : `${days} days`;
}

/** What is unsure, and in one word for a phone. */
const DOUBTS: Record<NonNullable<Item["question"]>, readonly [string, string]> = {
  card: ["Card unsure", "Card?"], printing: ["Printing unsure", "Printing?"], rarity: ["Rarity unsure", "Rarity?"], artwork: ["Artwork unsure", "Artwork?"],
  language: ["Language unsure", "Language?"], edition: ["Edition unsure", "Edition?"], possible_copy: ["Same card again?", "Again?"], product: ["Which product?", "Product?"],
};
export const doubtOf = ({ state, question }: Pick<Item, "state" | "question">): readonly [string, string] | undefined =>
  state === "needs_review" ? DOUBTS[question ?? "card"] : state === "reading" ? ["Reading", "Reading"] : undefined;
