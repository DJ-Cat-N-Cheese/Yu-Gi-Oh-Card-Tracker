import type { Library } from "../../data/library";
import type { Result } from "../../data/query/evaluate";
import { filterOptions } from "../../data/query/filter";

export type Part = "rarities" | "languages" | "conditions" | "kinds";
export const PARTS: Part[] = ["rarities", "languages", "conditions", "kinds"];

interface Share {
  value: string;
  label: string;
  copies: number;
}

/** How the copies on show are spread, the most first. `stacks` is the question of the page asked for stacks. */
export function sharesOf(library: Library, stacks: Result): Record<Part, Share[]> {
  const { rarities, printings, languages, conditions, cards } = library;
  const sums: Record<Part, Map<string, number>> = { rarities: new Map(), languages: new Map(), conditions: new Map(), kinds: new Map() };
  stacks.stack.forEach((stack, row) => {
    const copies = stacks.copies[row]!;
    if (stack < 0 || copies === 0) return;
    const names: Record<Part, string> = {
      rarities: rarities[printings.rarity[stacks.printing[row]!]!]!.label,
      languages: languages[library.stacks.language[stack]!]!,
      conditions: conditions[library.stacks.condition[stack]!]!,
      kinds: cards.kind[stacks.card[row]!] ?? "",
    };
    for (const part of PARTS) sums[part].set(names[part], (sums[part].get(names[part]) ?? 0) + copies);
  });
  const options = filterOptions(library);
  const list = (part: Part) =>
    [...sums[part]]
      .map(([value, copies]) => ({ value, copies, label: options[part].find((option) => option.value === value)?.label ?? (value || "Not known") }))
      .toSorted((a, b) => b.copies - a.copies);
  return { rarities: list("rarities"), languages: list("languages"), conditions: list("conditions"), kinds: list("kinds") };
}
