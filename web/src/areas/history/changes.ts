import { collectionName } from "../../data/openCollection";
import { money, shortDate } from "../../data/money";
import type { LogEntry } from "./words";

/** One field of what was changed. `old` and `now` are words; undefined: there was nothing, or nothing is left. */
export interface FieldChange {
  name: string;
  old: string | undefined;
  now: string | undefined;
  /** Stands in the entry, but is the same before and after. */
  same: boolean;
}
export interface Change {
  /** Of which card, or which part. */
  title: string;
  fields: FieldChange[];
}

type Fields = Record<string, unknown>;
export const isFields = (value: unknown): value is Fields => typeof value === "object" && value !== null && !Array.isArray(value);

/** Numbers that only the program needs. They stand in the raw form. */
const INNER = new Set(["card_id", "variant_id", "image_id"]);
const NAMES: Record<string, string> = {
  name: "Name", set_code: "Set code", first_edition: "First edition", storage_location: "Storage", storage_position: "Position", purchase_price: "Price paid",
  market_value: "Market value", purchase_date: "Bought on", priced_quantity: "Copies with a price", scanned_at: "Scanned", banlist: "Ban list", format_label: "Format",
  cover_card_id: "Cover", favorite: "Favourite", storage: "Storages", meta: "Collection", main: "Main Deck", extra: "Extra Deck", side: "Side Deck", desc: "Card text",
  atk: "ATK", def: "DEF", operation_id: "Action", mode: "Decks in it", other_files: "Other files",
};
const MODES: Record<string, string> = { move_to_main: "moved to the main folder", delete_contents: "deleted" };

/** `Price paid` for `purchase_price`; what has no name of its own is at least written like one. */
export function fieldName(field: string): string {
  const words = NAMES[field] ?? field.replaceAll("_", " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function valueWords(field: string, value: unknown): string {
  if (field === "storage_location" && !value) return "No storage";
  if (value === null || value === undefined || value === "") return "None";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if ((field === "purchase_price" || field === "market_value") && typeof value === "number") return money(value);
  if (field === "mode") return MODES[String(value)] ?? String(value);
  if (field === "folder" && value === "main") return "Main folder";
  if (field === "deck") return deckWords(String(value));
  if (typeof value === "string" && /^\d{4}-\d\d-\d\d$/.test(value)) return `${shortDate(value)} ${value.slice(0, 4)}`;
  if (Array.isArray(value)) return value.length === 0 ? "None" : value.map((one) => (typeof one === "object" ? JSON.stringify(one) : String(one))).join(", ");
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

/** `Tournament, Tide` for `Tournament/Tide.ydk` */
export const deckWords = (path: string): string => path.replace(/\.ydk$/i, "").replace(/^main\//, "").replaceAll("/", ", ");

const equal = (one: unknown, other: unknown) => JSON.stringify(one ?? null) === JSON.stringify(other ?? null);

function compared(old: Fields | undefined, now: Fields | undefined, path = ""): FieldChange[] {
  return [...new Set([...Object.keys(old ?? {}), ...Object.keys(now ?? {})])].filter((field) => !INNER.has(field)).flatMap((field) => {
    const [before, after] = [old?.[field], now?.[field]];
    const name = path ? `${path}, ${fieldName(field).toLowerCase()}` : fieldName(field);
    if ((isFields(before) || isFields(after)) && (before === undefined || before === null || isFields(before)) && (after === undefined || after === null || isFields(after)))
      return compared(before ?? undefined, after ?? undefined, name);
    return [{
      name, same: equal(before, after),
      old: old && field in old ? valueWords(field, before) : undefined,
      now: now && field in now ? valueWords(field, after) : undefined,
    }];
  });
}

const copiesIn = (row: Fields | undefined) => Number(row?.["quantity"] ?? 0);

/** One stack: its copies, and only what else is different. A stack that is new or gone counts from or to 0. */
function stackChange(old: Fields | undefined, now: Fields | undefined): Change {
  const row = (now ?? old)!;
  const fields = compared(old ?? row, now ?? row).filter(({ name }) => name !== "Name" && name !== "Quantity");
  return {
    title: [row["name"], row["set_code"]].filter(Boolean).join(", "),
    fields: [{ name: "Quantity", old: `${copiesIn(old)}`, now: `${copiesIn(now)}`, same: copiesIn(old) === copiesIn(now) }, ...fields],
  };
}

const printing = (row: unknown) => (isFields(row) ? `${row["card_id"]} ${row["variant_id"]} ${copiesIn(row)}` : "");

/** The same printing gone in one place and there in another is one stack that moved or was edited. */
function stackChanges(before: Fields, after: Fields): Change[] {
  const rows = (side: Fields, other: Fields) => Object.keys(side).filter((key) => !(key in other) && isFields(side[key]));
  const gone = rows(before, after);
  const come = rows(after, before);
  const changes: Change[] = [];
  for (const key of Object.keys(before)) if (key in after && isFields(before[key]) && isFields(after[key])) changes.push(stackChange(before[key], after[key]));
  for (const key of gone) {
    const at = come.findIndex((other) => printing(after[other]) === printing(before[key]));
    const [other] = at < 0 ? [] : come.splice(at, 1);
    changes.push(stackChange(before[key] as Fields, other === undefined ? undefined : (after[other] as Fields)));
  }
  return [...changes, ...come.map((key) => stackChange(undefined, after[key] as Fields))];
}

const counts = (cards: unknown) => {
  const found = new Map<number, number>();
  if (Array.isArray(cards)) for (const card of cards) found.set(Number(card), (found.get(Number(card)) ?? 0) + 1);
  return found;
};

function deckChanges(before: Fields, after: Fields, cardName: (passcode: number) => string): Change[] {
  return ["main", "extra", "side"].flatMap((section) => {
    const [old, now] = [counts(before[section]), counts(after[section])];
    const cards = [...new Set([...old.keys(), ...now.keys()])];
    return cards.length === 0 ? [] : [{
      title: fieldName(section),
      fields: cards.map((card) => ({ name: cardName(card), old: `${old.get(card) ?? 0}`, now: `${now.get(card) ?? 0}`, same: old.get(card) === now.get(card) })),
    }];
  });
}

/** What an entry of the log changed, in the words of the pages. */
export function changesOf({ before, after }: Pick<LogEntry, "before" | "after">, cardName: (passcode: number) => string): Change[] {
  const [old, now] = [isFields(before) ? before : {}, isFields(after) ? after : {}];
  if (Array.isArray(old["main"]) || Array.isArray(now["main"])) return deckChanges(old, now, cardName);
  const { cards: oldCards, ...oldRest } = old;
  const { cards: nowCards, ...nowRest } = now;
  const rest = compared(isFields(before) ? oldRest : undefined, isFields(after) ? nowRest : undefined);
  const plain = !isFields(before) && !isFields(after) && !equal(before, after)
    ? [{ name: "Value", old: before === null || before === undefined ? undefined : valueWords("", before), now: after === null || after === undefined ? undefined : valueWords("", after), same: false }]
    : [];
  return [
    ...(rest.length + plain.length > 0 ? [{ title: "", fields: [...rest, ...plain] }] : []),
    ...stackChanges(isFields(oldCards) ? oldCards : {}, isFields(nowCards) ? nowCards : {}),
  ];
}

/** `Main` for `Main.json`, `Main, Box` for `Main.json/Box`, `Tide` for `main/Tide.ydk`: how people call it. */
export function itemWords(id: string): string {
  const [file, ...rest] = id.split("/");
  if (/\.(json|ya?ml)$/i.test(file!)) return [collectionName(file!), ...rest].join(", ");
  return /\.ydk$/i.test(id) ? deckWords(id) : id;
}
