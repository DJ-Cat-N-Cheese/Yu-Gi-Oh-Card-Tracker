import type { components } from "../api/schema";
import { counted } from "../ui/Figures";
import { entryOf, isMissing, type Library, printingName } from "./library";
import { codeForLanguage } from "./setCodes";

type Schemas = components["schemas"];
type Operation = Schemas["BatchRequest"]["operations"][number];

/** What is to become of many copies. Undefined: it stays. */
export interface Changes {
  language?: string | undefined;
  condition?: string | undefined;
  firstEdition?: boolean | undefined;
  /** Null: out of every storage. */
  storage?: string | null | undefined;
}

/**
 * Only the stacks that become something else. Cost, days and scans stay with the copies.
 * `copiesOf`: how many of a stack, if not all.
 */
export function changeOperations(library: Library, stacks: readonly number[], { language, condition, firstEdition, storage }: Changes, copiesOf?: (stack: number) => number): Operation[] {
  const { printings, cards, vocabulary } = library;
  return stacks.flatMap((stack): Operation[] => {
    const entry = entryOf(library, stack);
    const copies = copiesOf?.(stack) ?? library.stacks.quantity[stack]!;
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
    return [{ op: "edit", entry, changes, ...(copies < library.stacks.quantity[stack]! && { copies }), ...(code !== old && { printing: { set_code: code, exact_code: true, not_in_catalog: isMissing(library, printing), rarity, image_id: image ?? cards.images[printings.card[printing]!]![0] ?? null } }) }];
  });
}

/** The copies that get another set code because of their language, with the first one as an example. */
export function codeChanges({ collection }: Library, operations: readonly Operation[]): { copies: number; from: string; to: string } | undefined {
  const coded = operations.flatMap((one) => (one.op === "edit" && one.printing?.set_code ? [{ entry: one.entry, copies: one.copies ?? one.entry.expected_quantity ?? 0, to: one.printing.set_code }] : []));
  const first = coded[0];
  if (!first || !collection) return undefined;
  const { variant_id: variants, set_code: codes } = collection.entries;
  return { copies: coded.reduce((sum, { copies }) => sum + copies, 0), from: codes[variants.indexOf(first.entry.variant_id!)]!, to: first.to };
}

/** What will happen, for the button and the message: some copies may only move, and others only change. */
export function changeWords(operations: readonly Operation[]): { button: string; done: string } {
  let [changed, moved, both, all] = [0, 0, 0, 0];
  for (const one of operations) {
    if (one.op !== "edit") continue;
    const copies = one.copies ?? one.entry.expected_quantity ?? 0;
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
