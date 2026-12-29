import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import { printingId, type PrintingName } from "../../data/addresses";

type Schemas = components["schemas"];
export type Entry = Schemas["CardEntry"];
export type Card = Schemas["ApiCard"];
export type Printing = Schemas["ApiCardSet"];
export type OwnCard = Schemas["OwnCard"];
export type CardChanges = Schemas["CardFieldsChange"];

/** More than anybody changes by hand. */
const ALL = 5000;

export const entryQuery = (card: number, language: string) =>
  queryOptions({
    queryKey: ["app", "entry", card, language],
    queryFn: ({ signal }) => take(api.GET("/api/v1/db/cards/{card_id}/entry", { params: { path: { card_id: card }, query: { language } }, signal })),
  });

export const ownQuery = queryOptions({
  queryKey: ["app", "own-changes"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/db/edits", { params: { query: { limit: ALL } }, signal })),
});

/**
 * When a set was last changed by hand, "" if never. `changes` in the order they were made: a set with a new code or
 * name is still the same one.
 */
export function setTimes(changes: Schemas["OwnSet"][]): (set: { code: string; name: string }) => string {
  let known: { code: string | null; name?: string | null; at: string }[] = [];
  for (const { set, renamed_to, name, corrected, at } of changes) {
    if (corrected) {
      const now = corrected.name ?? name;
      known = known.map((one) => (one.code === set && one.name === name ? { ...one, name: now } : one));
      known.push({ code: set, name: now, at: at ?? "" });
    } else if (renamed_to) {
      known = known.map((one) => (one.code === set ? { ...one, code: renamed_to } : one));
      known.push({ code: renamed_to, at: at ?? "" });
    }
  }
  return ({ code, name }) => known.findLast((one) => one.code === code && (one.name === undefined || one.name === name))?.at ?? "";
}

/** What was taken over from the old card database. */
export const keptQuery = queryOptions({
  queryKey: ["app", "kept-edits"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/db/overlay/migration/kept", { signal }))).items,
});

export const deletionsQuery = queryOptions({
  queryKey: ["app", "possible-deletions"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/db/overlay/migration/possible-deletions", { params: { query: { limit: ALL } }, signal })),
});

export const unreleasedQuery = queryOptions({
  queryKey: ["app", "unreleased"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/db/unreleased", { signal }))).items,
});

export const mainImage = (card: Card): number => card.card_images[0]?.id ?? card.id;
export const imageOf = (card: Card, printing: Printing): number => printing.card_image_id ?? mainImage(card);

/** Every artwork of a card: those of the card, and those that only a printing names. */
export function imagesOf(card: Card): number[] {
  return [...new Set([mainImage(card), ...card.card_images.map(({ id }) => id), ...card.card_sets.map((one) => imageOf(card, one))])];
}

/** The name of a printing in the address, as `idOfPrinting` gives it. */
export const nameOf = (card: Card, { set_code: code, set_rarity: rarity, card_image_id: image }: Printing): string => {
  const name: PrintingName = { code, rarity, image: image === undefined || image === mainImage(card) ? null : image };
  return printingId(name);
};

/** The printing with this name; the artwork decides only where several are alike. */
export function findPrinting(card: Card, name: string): Printing | undefined {
  const wanted = new URLSearchParams(name);
  const [code, rarity, image] = ["code", "rarity", "image"].map((key) => wanted.get(key)?.toLowerCase());
  const same = card.card_sets.filter((one) => one.set_code.toLowerCase() === code && one.set_rarity.toLowerCase() === rarity);
  return same.find((one) => `${imageOf(card, one)}` === (image ?? `${mainImage(card)}`)) ?? (same.length === 1 ? same[0] : undefined);
}

/** `?` is a value of its own on some cards and is stored as -1. Empty: the card has none. Undefined: no number. */
export function readValue(text: string): number | null | undefined {
  const typed = text.trim();
  if (typed === "") return null;
  if (typed === "?") return -1;
  return /^\d{1,5}$/.test(typed) ? Number(typed) : undefined;
}
export const valueText = (value: number | null | undefined): string => (value === null || value === undefined ? "" : value < 0 ? "?" : String(value));

export const NUMBERS = ["atk", "def", "level", "scale", "linkval"] as const;
const LISTS = ["typeline", "linkmarkers"] as const;
export const TEXTS = ["name", "type", "frameType", "race", "archetype", "attribute", "desc"] as const;
export type FieldName = (typeof NUMBERS)[number] | (typeof LISTS)[number] | (typeof TEXTS)[number];

const isNumber = (name: FieldName): name is (typeof NUMBERS)[number] => (NUMBERS as readonly string[]).includes(name);
const isList = (name: FieldName): name is (typeof LISTS)[number] => (LISTS as readonly string[]).includes(name);
const listOf = (text: string): string[] => text.split(",").map((part) => part.trim()).filter(Boolean);

/** A field of the card as its form shows it. */
export function fieldText(card: Card, name: FieldName): string {
  if (isNumber(name)) return valueText(card[name]);
  if (isList(name)) return (card[name] ?? []).join(", ");
  return card[name] ?? "";
}

/** All fields as the form shows them. */
export const textsOf = (card: Card): Record<FieldName, string> =>
  Object.fromEntries([...TEXTS, ...NUMBERS, ...LISTS].map((name) => [name, fieldText(card, name)])) as Record<FieldName, string>;

const NEEDED: Partial<Record<FieldName, string>> = { name: "Enter the name.", type: "Choose the card type.", frameType: "Choose the frame." };

/** What the server takes. */
const MOST: Partial<Record<FieldName, number>> = { level: 13, scale: 13, linkval: 8 };

export function wrongField(name: FieldName, text: string): string | undefined {
  if (NEEDED[name] && !text.trim()) return NEEDED[name];
  if (!isNumber(name)) return undefined;
  const value = readValue(text);
  if (value === undefined) return "Enter a number, ? or nothing.";
  const most = MOST[name];
  return most !== undefined && value !== null && value > most ? `Enter a number from 0 to ${most}.` : undefined;
}

/** Only what is different: every field that is sent stays a change for good. */
export function changesOf(card: Card, typed: Partial<Record<FieldName, string>>): CardChanges {
  const changes: Partial<Record<FieldName, string | number | string[] | null>> = {};
  for (const [name, text] of Object.entries(typed) as [FieldName, string][]) {
    if (isList(name)) {
      if (listOf(text).join() !== (card[name] ?? []).join()) changes[name] = listOf(text);
    } else if (text.trim() !== fieldText(card, name).trim()) changes[name] = isNumber(name) ? readValue(text)! : text.trim() || (name === "desc" ? "" : null);
  }
  return changes as CardChanges;
}

const WORDS: Record<string, string> = {
  name: "name", type: "card type", frameType: "frame", desc: "text", typeline: "type line", race: "type", atk: "ATK", def: "DEF", level: "level",
  scale: "scale", linkval: "link number", linkmarkers: "link arrows", attribute: "attribute", archetype: "archetype",
};

/** `Text, ATK, 2 printings added` */
export function ownWords(own: OwnCard): string {
  if (own.deleted) return "Deleted";
  const parts = [
    ...(own.is_own ? ["own card"] : []),
    ...own.fields.map((name) => WORDS[name] ?? name),
    ...([["added", own.added], ["changed", own.edited], ["deleted", own.removed]] as const)
      .filter(([, count]) => count > 0)
      .map(([what, count]) => `${count} ${count === 1 ? "printing" : "printings"} ${what}`),
  ];
  return capital(parts.join(", "));
}
const capital = (text: string): string => text.charAt(0).toUpperCase() + text.slice(1);

const LONG = 40;
type Kept = Schemas["OldEdit"];
/** `ATK 1200, the source has 1300 · Text` */
export function keptWords({ kind, set_code, set_rarity, fields }: Kept): string {
  if (set_code) return [set_code, set_rarity].filter(Boolean).join(", ");
  const show = (value: Kept["fields"][number]["mine"]) => (Array.isArray(value) ? value.join(" / ") : value === null || value === "" ? "nothing" : String(value));
  return fields.map(({ field, mine, source }) => {
    const [name, here, there] = [capital(WORDS[field] ?? field), show(mine), show(source)];
    return kind === "missing_locally" || here.length + there.length > LONG ? name : `${name} ${here}, the source has ${there}`;
  }).join(" · ");
}

/** "Use the source" gives up every own value of the card, also those that did not come from the old version. */
export const alsoGivenUp = ({ card_id, fields }: Kept, own: readonly OwnCard[] | undefined): string[] =>
  (own?.find((card) => card.card_id === card_id)?.fields ?? []).filter((name) => !fields.some(({ field }) => field === name)).map((name) => capital(WORDS[name] ?? name));

/** The form that set codes have, as the server asks for it. */
export const notASetCode = (code: string): string | undefined =>
  code.length > 20 || !/^[A-Za-z0-9?]+(-[A-Za-z0-9?]+)*$/.test(code) ? "Only letters, digits and hyphens, at most 20." : undefined;
