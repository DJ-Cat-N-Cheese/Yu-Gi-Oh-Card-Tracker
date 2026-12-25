import type { components } from "../../api/schema";
import { dayNumber, shortDate, today } from "../../data/money";

type FieldValue = components["schemas"]["CatalogQuestion"]["current"];

const FIELDS: Record<string, string> = {
  desc: "Text", race: "Type", type: "Card type", typeline: "Types", frameType: "Frame", atk: "ATK", def: "DEF", linkval: "Link rating", linkmarkers: "Link arrows",
  archetype: "Archetype", attribute: "Attribute", level: "Level", scale: "Scale", name: "Name", card_images: "Artworks", card_sets: "Printing", set_code: "Set code", rarity: "Rarity", language: "Language", card: "Card",
};
/** The name of a value of a card, as a player says it. */
export const fieldName = (field: string | null | undefined): string => (field ? (FIELDS[field] ?? field) : "");

export function fieldText(value: FieldValue | undefined): string {
  if (value === null || value === undefined || value === "") return "none";
  return Array.isArray(value) ? value.join(" / ") : String(value);
}

const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });
const localDay = (time: Date): string => `${time.getFullYear()}-${String(time.getMonth() + 1).padStart(2, "0")}-${String(time.getDate()).padStart(2, "0")}`;

/** `06:10` today, else `yesterday` or `12 Dec`. */
export function whenShort(iso: string): string {
  const time = new Date(iso);
  const day = localDay(time);
  const ago = dayNumber(today()) - dayNumber(day);
  return ago === 0 ? clock.format(time) : ago === 1 ? "yesterday" : shortDate(day);
}

/** `2.9 GB`, `340 MB`; never 0. */
export const sizeWords = (bytes: number): string => (bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(bytes / 1e6))} MB`);

/** `5 hours`, `12 minutes`: for an estimate. */
export function timeNeeded(seconds: number): string {
  const [count, unit] = seconds >= 5400 ? [Math.round(seconds / 3600), "hour"] : [Math.max(1, Math.round(seconds / 60)), "minute"];
  return `${count} ${unit}${count === 1 ? "" : "s"}`;
}

/** For a button that saves nothing of yours: "Not saved." would only raise a question. */
export const withoutNotSaved = (text: string): string => sentence(text.replace(/^Not saved[.:,]? /, ""));

/** What the server says about an error, as a sentence. */
export const sentence = (text: string): string => text.charAt(0).toUpperCase() + text.slice(1);

export function everyWords(hours: number): string {
  if (hours < 20) return `every ${hours} hours`;
  return hours < 160 ? "daily" : "weekly";
}
