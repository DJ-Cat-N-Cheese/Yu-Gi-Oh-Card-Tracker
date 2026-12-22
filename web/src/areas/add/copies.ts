import type { components } from "../../api/schema";
import { stacksOfPrinting } from "../../data/copies";
import { groupOf, type Library, printingName } from "../../data/library";
import type { Result } from "../../data/query/evaluate";
import { codeForLanguage, splitSetCode, withoutRegion } from "../../data/setCodes";
import { counted } from "../../ui/Figures";

type Schemas = components["schemas"];
type Operation = Schemas["BatchRequest"]["operations"][number];

/** What new copies are. */
export interface NewCopies {
  language: string;
  condition: string;
  firstEdition: boolean;
  /** Null: in no storage. */
  storage: string | null;
}

/**
 * The catalog can list a printing once per language. Each is shown and added only once: the one in `language` if there
 * is one. For every printing the one that stands for it.
 */
export function onePerPrinting(library: Library, language: string): Int32Array {
  const { printings, cards, vocabulary: { regions } } = library;
  const standsFor = Int32Array.from(printings.card, (_, printing) => printing);
  const isIn = (printing: number) => regions[splitSetCode(printings.code[printing]!, regions)[1]] === language;
  for (let card = 0; card < cards.id.length; card++) {
    const all = groupOf(library.printingsOfCard, card);
    if (all.length < 2) continue;
    const same = new Map<string, number[]>();
    for (const printing of all) {
      const key = `${withoutRegion(printings.code[printing]!, regions)}|${printings.rarity[printing]}|${printings.image[printing] ?? cards.images[card]![0] ?? ""}`;
      same.set(key, [...(same.get(key) ?? []), printing]);
    }
    for (const group of same.values()) {
      const chosen = group.find(isIn) ?? group[0]!;
      for (const printing of group) standsFor[printing] = chosen;
    }
  }
  return standsFor;
}

/** The copies of a printing in every language. */
export function stacksInAllLanguages(library: Library, standsFor: Int32Array, printing: number): number[] {
  return [...groupOf(library.printingsOfCard, library.printings.card[printing]!)]
    .filter((other) => standsFor[other] === standsFor[printing])
    .flatMap((other) => [...stacksOfPrinting(library, other)])
    .filter((stack) => library.stacks.quantity[stack]! > 0);
}

/** Each printing once. With a search or filter that only one language passes, that one stays. */
export function oncePerPrinting(result: Result, standsFor: Int32Array): Result {
  const chosen = new Map<number, number>();
  result.printing.forEach((printing, row) => {
    const one = standsFor[printing]!;
    if (!chosen.has(one) || printing === one) chosen.set(one, row);
  });
  const rows = [...chosen.values()].toSorted((a, b) => a - b);
  if (rows.length === result.totals.rows) return result;
  const pick = (column: Int32Array) => Int32Array.from(rows, (row) => column[row]!);
  return {
    ...result, card: pick(result.card), printing: pick(result.printing), stack: pick(result.stack), copies: pick(result.copies),
    from: Uint8Array.from(rows, (row) => result.from[row]!), totals: { ...result.totals, rows: rows.length, printings: rows.length },
  };
}

/** Cards of this result, one row each, that the catalog knows no printing of. They are added on their own page. */
export const withoutPrinting = (library: Library, { card }: Pick<Result, "card">): number[] => [...card].filter((one) => groupOf(library.printingsOfCard, one).length === 0);

/** One more step for `batch`: copies of a printing as the new ones are. */
export function addOperation(library: Library, printing: number, copies: NewCopies, quantity: number, rarity?: string) {
  const { cards, printings, vocabulary } = library;
  const card = printings.card[printing]!;
  const known = printingName(library, printing);
  return {
    op: "add" as const, card_id: cards.id[card]!, set_code: codeForLanguage(known.code, copies.language, vocabulary.regions), exact_code: true, rarity: rarity ?? known.rarity,
    image_id: known.image ?? cards.images[card]![0] ?? null, quantity, language: copies.language,
    condition: copies.condition as Schemas["EntryRefModel"]["condition"], first_edition: copies.firstEdition, storage_location: copies.storage,
  };
}
export type AddOperation = ReturnType<typeof addOperation>;

/** The stack that these copies went to. */
export const isStackOf = (stack: Schemas["CollectionStack"], one: AddOperation): boolean =>
  stack.card_id === one.card_id && stack.set_code === one.set_code && stack.rarity === one.rarity && (stack.image_id ?? one.image_id) === one.image_id && stack.language === one.language &&
  stack.condition === one.condition && stack.first_edition === one.first_edition && (stack.storage_location ?? null) === one.storage_location && !stack.storage_position;

export interface DeckLine {
  set_code: string;
  name: string;
  rarity: string;
  quantity: number;
}

/** The cards of a printed deck in the catalog. `missing`: those it does not have; they are named and not added. */
export function deckInCatalog(library: Library, lines: readonly DeckLine[]): { found: { line: DeckLine; printing: number }[]; missing: DeckLine[] } {
  const { printings, rarities } = library;
  const wanted = new Set(lines.map(({ set_code }) => set_code));
  const byCode = new Map<string, number[]>();
  for (let printing = 0; printing < printings.listed; printing++) {
    const code = printings.code[printing]!;
    if (wanted.has(code)) byCode.set(code, [...(byCode.get(code) ?? []), printing]);
  }
  const found: { line: DeckLine; printing: number }[] = [];
  const missing: DeckLine[] = [];
  for (const line of lines) {
    const all = byCode.get(line.set_code);
    const printing = all?.find((one) => rarities[printings.rarity[one]!]!.label === line.rarity) ?? all?.[0];
    if (printing === undefined) missing.push(line);
    else found.push({ line, printing });
  }
  return { found, missing };
}

/** What is to become of many copies. Undefined: it stays. */
export interface Changes {
  language?: string | undefined;
  condition?: string | undefined;
  firstEdition?: boolean | undefined;
  /** Null: out of every storage. */
  storage?: string | null | undefined;
}

/** Only the stacks that become something else. Cost, days and scans stay with the copies. */
export function changeOperations(library: Library, stacks: readonly number[], { language, condition, firstEdition, storage }: Changes, entryOf: (stack: number) => Schemas["EntryRefModel"]): Operation[] {
  const { printings, cards, vocabulary } = library;
  return stacks.flatMap((stack): Operation[] => {
    const entry = entryOf(stack);
    const changes: Schemas["EntryChanges"] = {
      ...(language !== undefined && language !== entry.language && { language }),
      ...(condition !== undefined && condition !== entry.condition && { condition: condition as NonNullable<Schemas["EntryChanges"]["condition"]> }),
      ...(firstEdition !== undefined && firstEdition !== entry.first_edition && { first_edition: firstEdition }),
      ...(storage !== undefined && storage !== entry.storage_location && { storage_location: storage }),
    };
    if (Object.keys(changes).length === 0) return [];
    const printing = library.stacks.printing[stack]!;
    const old = library.stacks.code[stack]!;
    const code = changes.language ? codeForLanguage(old, changes.language, vocabulary.regions) : old;
    const { rarity, image } = printingName(library, printing);
    return [{ op: "edit", entry, changes, ...(code !== old && { printing: { set_code: code, exact_code: true, rarity, image_id: image ?? cards.images[printings.card[printing]!]![0] ?? null } }) }];
  });
}

/** What will happen, for the button and the message: some copies may only move, and others only change. */
export function changeWords(operations: readonly Operation[]): { button: string; done: string } {
  let [changed, moved, both, all] = [0, 0, 0, 0];
  for (const one of operations) {
    if (one.op !== "edit") continue;
    const copies = one.entry.expected_quantity ?? 0;
    const moves = one.changes.storage_location !== undefined;
    const changes = (one.printing ?? undefined) !== undefined || Object.keys(one.changes).some((what) => what !== "storage_location");
    all += copies;
    if (moves) moved += copies;
    if (changes) changed += copies;
    if (moves && changes) both += copies;
  }
  const words = (change: string, move: string) => {
    if (moved === 0) return `${change} ${counted(all, "copy")}`;
    if (changed === 0) return `${move} ${counted(all, "copy")}`;
    if (both === all) return `${change} and ${move.toLowerCase()} ${counted(all, "copy")}`;
    return `${change} ${changed.toLocaleString("en-US")}, ${move.toLowerCase()} ${counted(moved, "copy")}`;
  };
  return { button: words("Change", "Move"), done: words("Changed", "Moved") };
}

/** "German", "Near Mint", "1st edition": what new copies are, in words. */
export function newCopyWords({ vocabulary }: Library, { language, condition, firstEdition, storage }: NewCopies): string {
  return [
    vocabulary.languages.find(({ id }) => id === language)?.label ?? language,
    vocabulary.conditions.find(({ id }) => id === condition)?.label ?? condition,
    firstEdition ? "1st edition" : "Unlimited",
    storage ?? "No storage",
  ].join(", ");
}

