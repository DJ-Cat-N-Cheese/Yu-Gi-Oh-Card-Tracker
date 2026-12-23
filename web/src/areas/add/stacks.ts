import { type CopyTraits, entryOf, groupOf, isLimited, type Library, traitsOf } from "../../data/library";
import type { Filter } from "../../data/query/filter";
import type { components } from "../../api/schema";
import { type AddOperation, type NewCopies, stacksInAllLanguages } from "./copies";

type Schemas = components["schemas"];
type Entry = Omit<Schemas["EntryRefModel"], "expected_quantity">;

/** What makes copies equal, so that they lie in one stack. */
export interface Kind {
  card_id: number;
  set_code: string;
  rarity: string;
  image_id: number | null;
  language: string;
  condition: Entry["condition"];
  first_edition: boolean;
  storage_location: string | null;
  storage_position: string | null;
}

export const isSame = (a: Kind, b: Kind): boolean =>
  a.card_id === b.card_id && a.set_code === b.set_code && a.rarity === b.rarity && (a.image_id ?? b.image_id) === (b.image_id ?? a.image_id) && a.language === b.language &&
  a.condition === b.condition && a.first_edition === b.first_edition && a.storage_location === b.storage_location && a.storage_position === b.storage_position;

/** Older files write some languages in small letters; they are the same language, as in the library. */
const languageOf = (language: string): string => language.toUpperCase();

/** Whether the filters for copies let it through, as `stackTest` of `evaluate` does. */
export const passes = ({ language, condition, storage_location, first_edition }: Kind, { languages, conditions, storages, firstEdition }: Filter): boolean =>
  (languages.length === 0 || languages.includes(languageOf(language))) && (conditions.length === 0 || conditions.includes(condition)) &&
  (storages.length === 0 || storages.includes(storage_location ?? "")) && (firstEdition === undefined || firstEdition === first_edition);

/** How many more, or fewer, of this kind are on their way. */
export const onItsWay = (coming: readonly Coming[], kind: Kind): number => coming.reduce((sum, one) => sum + (isSame(one.kind, kind) ? one.copies : 0), 0);

/** The kind of the copies that an operation adds. */
export const kindOf = ({ card_id, set_code, rarity, image_id, language, condition, first_edition, storage_location }: AddOperation, position: string | null = null): Kind =>
  ({ card_id, set_code, rarity, image_id, language, condition, first_edition, storage_location, storage_position: position });

export const kindOfAnswer = ({ card_id, set_code, rarity, image_id, language, condition, first_edition, storage_location, storage_position }: Schemas["CollectionStack"]): Kind =>
  ({ card_id, set_code, rarity, image_id: image_id ?? null, language, condition: condition as Entry["condition"], first_edition, storage_location: storage_location ?? null, storage_position: storage_position ?? null });

export function kindOfStack(library: Library, stack: number): Kind {
  const { printings, rarities, collection } = library;
  const { card_id, language, condition, first_edition, storage_location, storage_position } = entryOf(library, stack);
  const printing = library.stacks.printing[stack]!;
  return {
    card_id, set_code: library.stacks.code[stack]!, rarity: collection!.rarities[collection!.entries.rarity[stack]!] ?? rarities[printings.rarity[printing]!]!.label,
    image_id: collection!.entries.image_id[stack] ?? null, language: language!, condition: condition!, first_edition: first_edition!, storage_location: storage_location ?? null, storage_position: storage_position ?? null,
  };
}

export function traitsOfKind({ vocabulary }: Library, { language, condition, first_edition: firstEdition, storage_location: storage, storage_position: position, set_code }: Kind): CopyTraits {
  return {
    language: vocabulary.languages.find(({ id }) => id === languageOf(language)) ?? { id: language, label: language },
    condition: vocabulary.conditions.find(({ id }) => id === condition) ?? { id: condition, label: condition, short: condition },
    firstEdition, limited: isLimited(vocabulary, set_code), storage, position,
  };
}

/** The printing in the catalog. Each artwork is one of its own; without a number it is the first artwork of the card. */
export function printingOfKind({ cards, printings, printingsOfCard, rarities }: Library, { card_id, set_code, rarity, image_id }: Kind): number | undefined {
  const card = cards.id.indexOf(card_id);
  if (card < 0) return undefined;
  const main = cards.images[card]![0];
  const all = [...groupOf(printingsOfCard, card)].filter((one) => printings.code[one] === set_code && rarities[printings.rarity[one]!]!.label === rarity);
  return all.find((one) => (printings.image[one] ?? main) === (image_id ?? main)) ?? all.find((one) => printings.image[one] === null) ?? all[0];
}

/** A change on its way: so many copies more, or less, of this kind. */
export interface Coming {
  kind: Kind;
  copies: number;
}

/** Equal copies that one can be taken out of. */
export interface Source {
  kind: Kind;
  /** Undefined while its first copy is still on its way. */
  stack?: number;
  /** With what is on its way. */
  copies: number;
  traits: CopyTraits;
  /** They are like the new copies above the cards. */
  fits: boolean;
}

/** Of a printing, in every language: where a copy can be taken from now, also one that is still being added. */
export function sourcesOf(library: Library, standsFor: Int32Array, printing: number, copies: NewCopies, coming: readonly Coming[]): Source[] {
  const fits = (kind: Kind) => languageOf(kind.language) === copies.language && kind.condition === copies.condition && kind.first_edition === copies.firstEdition && kind.storage_location === copies.storage;
  const found: Source[] = stacksInAllLanguages(library, standsFor, printing).map((stack) => {
    const kind = kindOfStack(library, stack);
    return { kind, stack, copies: library.stacks.quantity[stack]!, traits: traitsOf(library, stack), fits: fits(kind) };
  });
  for (const { kind, copies: more } of coming) {
    const source = found.find((one) => isSame(one.kind, kind));
    if (source) source.copies += more;
    else {
      found.push({ kind, copies: more, fits: fits(kind), traits: traitsOfKind(library, kind) });
    }
  }
  return found.filter((one) => one.copies > 0);
}

/**
 * Which copy goes: one like the new copies, else the only kind there is, else the kind that was chosen for this card
 * before. Undefined: it has to be asked.
 */
export function sourceToTake(sources: readonly Source[], chosen: Kind | undefined): Source | undefined {
  const like = sources.filter(({ fits }) => fits);
  const loose = like.filter(({ kind }) => kind.storage_position === null);
  // Older copies without an artwork lie in a stack of their own, but nobody could tell the two apart.
  for (const some of [loose, like, sources]) if (some[0] && some.every(({ kind }) => isSame(kind, some[0]!.kind))) return some[0];
  return chosen && sources.find(({ kind }) => isSame(kind, chosen));
}
