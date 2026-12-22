import type { components } from "../../api/schema";
import { counted } from "../../ui/Figures";
import { fieldName, fieldText } from "./words";

type Schemas = components["schemas"];

const LANGUAGES = new Intl.DisplayNames("en", { type: "language" });

/** One update of all languages, or one correction of what was wrong before. */
export interface Change {
  id: string;
  /** What each language of an update did, English first. */
  parts: readonly { id: string; language: string }[];
  what: "update" | "repair";
  at: string;
  title: string;
  isUndone: boolean;
  /** What an earlier undo left; it can be tried again. */
  kept: number;
}

export interface ChangeLine {
  key: string;
  card: number;
  name: string;
  detail: string;
  before?: string;
  after?: string;
}

export const ONLY_PRICES = "Only prices";
function updateWords({ cards, printings, fields }: Schemas["CatalogCounts"]): string {
  const news = [cards > 0 && counted(cards, "card"), printings > 0 && counted(printings, "printing")].filter(Boolean).join(", ");
  const texts = fields > 0 ? `${fields.toLocaleString("en-US")} ${fields === 1 ? "value" : "values"} changed` : "";
  return [news && `${news} new`, texts].filter(Boolean).join(", ") || ONLY_PRICES;
}

/** Newest first. The languages of one update are one line with the numbers of the English cards, or of the first language with news: they repeat the same cards. */
export function allChanges(runs: readonly Schemas["CatalogUpdate"][], repairs: readonly Schemas["RepairResult"][]): Change[] {
  const updates = new Map<string, Schemas["CatalogUpdate"][]>();
  for (const run of runs) {
    const key = run.run ?? run.id;
    updates.set(key, [...(updates.get(key) ?? []), run]);
  }
  const size = ({ counts: { cards, printings, fields } }: Schemas["CatalogUpdate"]) => cards + printings + fields;
  const lines = [...updates.values()].map((languages): Change => {
    const ordered = languages.toSorted((a, b) => Number(b.language === "en") - Number(a.language === "en") || size(b) - size(a));
    const news = ordered.filter((one) => size(one) > 0);
    const shown = news[0] ?? ordered[0]!;
    return { id: shown.id, parts: (news.length > 0 ? news : [shown]).map(({ id, language }) => ({ id, language })), what: "update", at: shown.at, title: updateWords(shown.counts), isUndone: languages.every(({ undone }) => undone), kept: languages.reduce((sum, { kept }) => sum + (kept ?? 0), 0) };
  });
  const corrections = repairs.map((one): Change => ({ id: one.id, parts: [], what: "repair", at: one.at, title: `${counted(one.corrected, "entry")} corrected`, isUndone: one.undone, kept: one.kept }));
  return [...lines, ...corrections].toSorted((a, b) => b.at.localeCompare(a.at));
}

/** `language` is said if it is not English. */
export function linesOfUpdate(changes: readonly Schemas["CatalogChange"][], language = "en"): ChangeLine[] {
  const where = language === "en" ? undefined : LANGUAGES.of(language);
  return changes.map(({ kind, card_id, name, set_code, rarity, printings, field, current, proposed }, at) => {
    const line = { key: `${at}`, card: card_id, name };
    if (kind === "card") return { ...line, detail: [where, "New card", printings && counted(printings, "printing")].filter(Boolean).join(" · ") };
    if (kind === "printing") return { ...line, detail: [where, "New", set_code, rarity].filter(Boolean).join(" · ") };
    if (kind === "artwork") return { ...line, detail: [where, "New artwork"].filter(Boolean).join(" · ") };
    return { ...line, detail: [where, fieldName(field)].filter(Boolean).join(" · "), before: fieldText(current), after: fieldText(proposed) };
  });
}

function repairText(value: Schemas["RepairChange"]["before"]): string {
  if (typeof value === "object" && value !== null && !Array.isArray(value)) return Object.entries(value).map(([field, one]) => `${fieldName(field)}: ${fieldText(one)}`).join(", ");
  return Array.isArray(value) ? value.join(" ") : fieldText(value);
}

export function linesOfRepair(changes: readonly Schemas["RepairChange"][]): ChangeLine[] {
  return changes.map(({ card_id, name, before, after, copies, reason }, at) => ({
    key: `${at}`,
    card: card_id,
    name: name ?? `Card ${card_id}`,
    detail: [copies ? counted(copies, "copy") : "", reason].filter(Boolean).join(" · "),
    before: repairText(before),
    after: repairText(after),
  }));
}
