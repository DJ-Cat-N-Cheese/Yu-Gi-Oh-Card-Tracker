import type { components } from "../../api/schema";
import { entryOf, type Library, printingName, printingPrice, traitsOf } from "../../data/library";
import type { Result } from "../../data/query/evaluate";

type Schemas = components["schemas"];

// New columns go at the end: whoever reads the file by position finds the others where they were.
const COLUMNS = [
  "name", "card_id", "set_code", "rarity", "language", "condition", "first_edition", "quantity", "storage", "position", "price_today", "currency",
  "purchase_price", "priced_quantity", "purchase_date", "market_value", "scanned_at", "variant_id", "image_id",
  "storage_type", "storage_layout", "storage_pages", "storage_rows", "storage_columns", "storage_dividers", "storage_description", "storage_set_code", "storage_image",
] as const;
type Line = Record<(typeof COLUMNS)[number], string | number | boolean | string[] | null>;
/** What is stored of one kind of copy and is not on the page: what Import needs to bring it back. */
type Kept = Pick<Line, "purchase_price" | "priced_quantity" | "purchase_date" | "market_value" | "scanned_at" | "variant_id" | "image_id" |
  "storage_type" | "storage_layout" | "storage_pages" | "storage_rows" | "storage_columns" | "storage_dividers" | "storage_description" | "storage_set_code" | "storage_image">;

const NOTHING_KEPT: Kept = {
  purchase_price: null, priced_quantity: null, purchase_date: null, market_value: null, scanned_at: null, variant_id: null, image_id: null,
  storage_type: null, storage_layout: null, storage_pages: null, storage_rows: null, storage_columns: null, storage_dividers: null,
  storage_description: null, storage_set_code: null, storage_image: null,
};

const stackKey = (...parts: (string | number | boolean | null | undefined)[]): string => JSON.stringify(parts.map((part) => part ?? ""));

/** By stack, as `entryOf` names it. */
function keptOf({ cards, storage_definitions: storages }: Schemas["Collection"]): Map<string, Kept> {
  const found = new Map<string, Kept>();
  const defined = new Map((storages ?? []).map((one) => [one.name, one]));
  for (const card of cards ?? []) {
    for (const variant of card.variants ?? []) {
      for (const entry of variant.entries ?? []) {
        const storage = defined.get(entry.storage_location ?? "");
        const price = entry.purchase_price || null; // 0: not known
        found.set(stackKey(card.card_id, variant.variant_id, entry.condition, entry.language, entry.first_edition, entry.storage_location, entry.storage_position), {
          purchase_price: price,
          priced_quantity: price === null ? null : entry.priced_quantity ?? null,
          purchase_date: entry.purchase_date ?? null,
          market_value: entry.market_value || null,
          scanned_at: entry.scanned_at ?? null,
          variant_id: variant.variant_id,
          image_id: variant.image_id ?? null,
          storage_type: storage?.type ?? null,
          storage_layout: storage?.layout_type ?? null,
          storage_pages: storage?.pages ?? null,
          storage_rows: storage?.rows ?? null,
          storage_columns: storage?.cols ?? null,
          storage_dividers: storage?.dividers?.length ? storage.dividers : null,
          storage_description: storage?.description || null,
          storage_set_code: storage?.set_code ?? null,
          storage_image: storage?.image_path ?? null,
        });
      }
    }
  }
  return found;
}

/**
 * One line for each kind of copy that is shown, in the order of the list. `stacks` is the question asked for stacks.
 * `collection` is the open one as it is stored: without it no line would carry what was paid.
 */
export function exportLines(library: Library, stacks: Result, collection?: Schemas["Collection"]): Line[] {
  const { cards, printings } = library;
  const kept = collection && keptOf(collection);
  return Array.from({ length: stacks.totals.rows }, (_, row): Line => {
    const [card, printing, stack] = [stacks.card[row]!, stacks.printing[row]!, stacks.stack[row]!];
    const traits = stack < 0 ? undefined : traitsOf(library, stack);
    const price = printing < 0 ? undefined : printingPrice(library, printing);
    let stored = NOTHING_KEPT;
    if (kept && stack >= 0) {
      const named = entryOf(library, stack);
      const found = kept.get(stackKey(named.card_id, named.variant_id, named.condition, named.language, named.first_edition, named.storage_location, named.storage_position));
      if (!found) throw new Error("The collection changed while it was exported. Export it again.");
      stored = found;
    }
    return {
      name: cards.name[card]!,
      card_id: cards.id[card]!,
      set_code: stack >= 0 ? library.stacks.code[stack]! : printing < 0 ? null : printings.code[printing]!,
      rarity: printing < 0 ? null : printingName(library, printing).rarity,
      language: traits?.language.id ?? null,
      condition: traits?.condition.id ?? null,
      first_edition: traits?.firstEdition ?? null,
      quantity: stacks.copies[row]!,
      storage: traits?.storage ?? null,
      position: traits?.position ?? null,
      price_today: price?.amount ?? null,
      currency: price ? price.currency : null,
      ...stored,
    };
  });
}

/** A text that begins like a formula would be run by a spreadsheet; the apostrophe keeps it a text. */
function cell(said: Line[keyof Line]): string {
  const value = Array.isArray(said) ? JSON.stringify(said) : said;
  if (typeof value !== "string") return value === null ? "" : `${value}`;
  const text = /^[=+\-@\t\r]/.test(value) ? `'${value}` : value;
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}

export const asCsv = (lines: Line[]): string => [COLUMNS.join(","), ...lines.map((line) => COLUMNS.map((name) => cell(line[name])).join(","))].join("\r\n") + "\r\n";

export function saveFile(name: string, text: string, type: string): void {
  // The mark at the start tells spreadsheets that it is UTF-8.
  const address = URL.createObjectURL(new Blob([type === "text/csv" ? "\uFEFF" : "", text], { type }));
  const link = document.createElement("a");
  link.href = address;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(address), 10_000);
}
