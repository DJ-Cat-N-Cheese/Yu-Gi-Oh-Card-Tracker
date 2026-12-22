import type { PriceValue, TotalValue } from "../../data/money";
import { fold } from "../../data/text";
import type { Item } from "./data";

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

export type Order = "newest" | "oldest" | "name" | "code" | "rarity";
export const ORDERS: Record<Order, string> = { newest: "Newest first", oldest: "Oldest first", name: "Name", code: "Set code", rarity: "Rarity" };

export interface ListQuestion {
  text: string;
  order: Order;
  rarity: string | undefined;
  set: string | undefined;
  uncertain: boolean;
}

export const setOf = (code: string | null): string | undefined => code?.split("-", 1)[0]?.toUpperCase() || undefined;
export const isUncertain = ({ state }: Item): boolean => state !== "ready";

const collator = new Intl.Collator("en", { sensitivity: "base", numeric: true });
const last = "\uffff";

export function chosenItems(items: readonly Item[], { text, order, rarity, set, uncertain }: ListQuestion): Item[] {
  const words = fold(text).split(" ").filter(Boolean);
  const found = items.filter((item) => {
    const all = fold([item.name, item.set_code, item.rarity, item.storage, item.position].filter(Boolean).join(" "));
    const joined = all.replaceAll(" ", "");
    return words.every((word) => all.includes(word) || joined.includes(word))
      && (rarity === undefined || item.rarity === rarity) && (set === undefined || setOf(item.set_code) === set) && (!uncertain || isUncertain(item));
  });
  const key: Record<"name" | "code" | "rarity", (item: Item) => string> = {
    name: (item) => item.name ?? last, code: (item) => item.set_code ?? last, rarity: (item) => item.rarity ?? last,
  };
  return found.toSorted((a, b) => {
    if (order === "newest") return b.order - a.order;
    if (order === "oldest") return a.order - b.order;
    return collator.compare(key[order](a), key[order](b)) || b.order - a.order;
  });
}

/** The cards that will be saved and what they are worth. Undefined while prices load. */
export function valueOf(items: readonly Item[], price: (item: Item) => PriceValue | undefined): TotalValue | undefined {
  let cents = 0;
  let uncertain = 0;
  let copiesWithoutPrice = 0;
  for (const item of items) {
    if (item.state !== "ready") continue;
    const found = price(item);
    if (!found) return undefined;
    if (found.amount === null) copiesWithoutPrice++;
    else {
      const own = Math.round(found.amount * 100);
      cents += own;
      if (found.state === "low" || found.state === "offer_only") uncertain += own;
    }
  }
  return { amount: cents / 100, currency: "EUR", uncertain: uncertain / 100, copiesWithoutPrice };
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

const DOUBTS: Record<NonNullable<Item["question"]>, string> = {
  card: "Card unsure", printing: "Printing unsure", rarity: "Rarity unsure", artwork: "Artwork unsure", language: "Language unsure",
  edition: "Edition unsure", possible_copy: "Same card again?",
};
export const doubtOf = ({ state, question }: Item): string | undefined =>
  state === "needs_review" ? DOUBTS[question ?? "card"] : state === "reading" ? "Reading" : undefined;
