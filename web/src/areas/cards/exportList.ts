import { type Library, printingName, printingPrice, traitsOf } from "../../data/library";
import type { Result } from "../../data/query/evaluate";

const COLUMNS = ["name", "card_id", "set_code", "rarity", "language", "condition", "first_edition", "quantity", "storage", "position", "price", "currency"] as const;
type Line = Record<(typeof COLUMNS)[number], string | number | boolean | null>;

/** One line for each kind of copy that is shown, in the order of the list. `stacks` is the question asked for stacks. */
export function exportLines(library: Library, stacks: Result): Line[] {
  const { cards, printings } = library;
  return Array.from({ length: stacks.totals.rows }, (_, row): Line => {
    const [card, printing, stack] = [stacks.card[row]!, stacks.printing[row]!, stacks.stack[row]!];
    const traits = stack < 0 ? undefined : traitsOf(library, stack);
    const price = printing < 0 ? undefined : printingPrice(library, printing);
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
      price: price?.amount ?? null,
      currency: price ? price.currency : null,
    };
  });
}

/** A text that begins like a formula would be run by a spreadsheet; the apostrophe keeps it a text. */
function cell(value: Line[keyof Line]): string {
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
