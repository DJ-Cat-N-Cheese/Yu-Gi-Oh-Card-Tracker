import { keyOf } from "../../data/collectionChange";
import { type CopyTraits, groupOf, isLimited, type Library, traitsOf } from "../../data/library";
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

type Collection = Schemas["CompactCollection"];
function kindOfRow({ entries, rarities, conditions, languages, storages }: Collection, row: number): Kind {
  const storage = entries.storage[row] ?? null;
  return {
    card_id: entries.card_id[row]!, set_code: entries.set_code[row]!, rarity: rarities[entries.rarity[row]!]!, image_id: entries.image_id[row] ?? null, language: languages[entries.language[row]!]!,
    condition: conditions[entries.condition[row]!] as Kind["condition"], first_edition: entries.first_edition[row]!, storage_location: storage === null ? null : storages[storage]!.name, storage_position: entries.position[row] ?? null,
  };
}
export const kindOfStack = ({ collection }: Library, stack: number): Kind => kindOfRow(collection!, stack);

/** All loaded copies of this kind. */
export const copiesOfKind = (collection: Collection, kind: Kind): number =>
  collection.entries.quantity.reduce((sum, copies, row) => (collection.entries.card_id[row] === kind.card_id && isSame(kindOfRow(collection, row), kind) ? sum + copies : sum), 0);

/**
 * How many copies more or fewer are loaded than the page shows. An answer is loaded a moment before it is drawn, and its change is no
 * longer on its way then: without this a press in between would see one copy too few or too many.
 */
export function notDrawn(drawn: Collection | undefined, loaded: Collection | undefined): Coming[] {
  if (!drawn || !loaded || drawn === loaded) return [];
  const all = new Map<string, Coming>();
  for (const [collection, sign] of [[loaded, 1], [drawn, -1]] as const) {
    collection.entries.quantity.forEach((copies, row) => {
      const key = keyOf(collection, row);
      all.set(key, { kind: all.get(key)?.kind ?? kindOfRow(collection, row), copies: (all.get(key)?.copies ?? 0) + sign * copies });
    });
  }
  return [...all.values()].filter(({ copies }) => copies !== 0);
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
