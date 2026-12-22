import type { PrintingName } from "./addresses";
import { copiesOf, type CopyTraits, groupOf, type Library, printingName, traitsOf } from "./library";


/** Some of the copies of a tile that share a mark. `all`: every one of them does. */
export interface Shared {
  sign: string;
  name: string;
  /** Condition id or `edition`, for the colour. */
  kind: string;
  copies: number;
  all: boolean;
}

export interface CopySummary {
  copies: number;
  languages: CopyTraits["language"][];
  /** What is not near mint and unlimited. */
  marks: Shared[];
  /** Every stack in words, one line each: `2 x German, Good, 1st edition, Blue Binder, Page 3`. */
  words: string[];
}

/** The set code that all these copies have, as stored: a German copy is not `LOB-EN001`. Undefined if they differ or there are none. */
export function sharedCode({ stacks: { code, quantity } }: Library, stacks: Iterable<number>): string | undefined {
  const codes = new Set([...stacks].filter((stack) => quantity[stack]! > 0).map((stack) => code[stack]!));
  return codes.size === 1 ? [...codes][0] : undefined;
}

export const BEST_KNOWN = "Near Mint";

/** `1st edition`, `Limited Edition` or nothing. Nobody marks an unlimited card. */
export function editionOf({ firstEdition, limited }: Pick<CopyTraits, "firstEdition" | "limited">): { sign: string; name: string } | undefined {
  if (firstEdition) return { sign: "1st", name: "1st edition" };
  return limited ? { sign: "LE", name: "Limited Edition" } : undefined;
}

/** `English, Near Mint, 1st edition`; with the place if it was asked for. */
export function copyWords(traits: CopyTraits): string {
  const { language, condition, storage, position } = traits;
  return [language.label, condition.label, editionOf(traits)?.name, storage === null ? "No storage" : storage, position].filter(Boolean).join(", ");
}

/** What a tile says about the copies it stands for. Empty stacks do not count. Near mint has a mark only with `nearMint`. */
export function summarise(library: Library, stacks: Iterable<number>, nearMint = false): CopySummary {
  const languages = new Map<string, CopyTraits["language"]>();
  const marks = new Map<string, Shared>();
  const words: string[] = [];
  let copies = 0;
  const mark = (kind: string, sign: string, name: string, quantity: number) => {
    const before = marks.get(name);
    marks.set(name, { kind, sign, name, copies: (before?.copies ?? 0) + quantity, all: false });
  };
  for (const stack of stacks) {
    const quantity = library.stacks.quantity[stack]!;
    if (quantity <= 0) continue;
    const traits = traitsOf(library, stack);
    copies += quantity;
    languages.set(traits.language.id, traits.language);
    if (nearMint || traits.condition.id !== BEST_KNOWN) mark(traits.condition.id, traits.condition.short, traits.condition.label, quantity);
    const edition = editionOf(traits);
    if (edition) mark("edition", edition.sign, edition.name, quantity);
    words.push((quantity > 1 ? `${quantity} x ` : "") + copyWords(traits));
  }
  return { copies, languages: [...languages.values()], marks: [...marks.values()].map((one) => ({ ...one, all: one.copies === copies })), words };
}

export const stacksOfPrinting = (library: Library, printing: number): Int32Array => groupOf(library.stacksOfPrinting, printing);

export function stacksOfCard(library: Library, card: number): number[] {
  return [...groupOf(library.printingsOfCard, card)].flatMap((printing) => [...stacksOfPrinting(library, printing)]);
}


/**
 * The printing a card's page opens with: the one in the address, otherwise the one whose price stands for the card in
 * the list. The cheapest the owner has, then the cheapest there is, then the first. -1 for a card without any.
 */
export function openPrinting(library: Library, card: number, wanted?: PrintingName): number {
  const all = [...groupOf(library.printingsOfCard, card)];
  if (wanted) {
    const same = all.filter((printing) => {
      const { code, rarity } = printingName(library, printing);
      return code === wanted.code && rarity === wanted.rarity;
    });
    const found = same.find((printing) => (library.printings.image[printing] ?? null) === (wanted.image ?? null)) ?? same[0];
    if (found !== undefined) return found;
  }
  const owned = all.filter((printing) => copiesOf(library, printing) > 0);
  const cents = (printing: number) => library.printings.cents[printing]!;
  const cheapest = (some: number[]) => some.filter((printing) => cents(printing) >= 0).toSorted((a, b) => cents(a) - cents(b))[0];
  return cheapest(owned) ?? owned[0] ?? cheapest(all) ?? all[0] ?? -1;
}
