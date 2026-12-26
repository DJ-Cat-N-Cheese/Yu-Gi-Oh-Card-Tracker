import { type Library, rarityName } from "../library";

/** Limits; an open side is undefined, so 0 is a limit like any other. */
export interface Range {
  min?: number | undefined;
  max?: number | undefined;
}

/** `unpriced`: what has no price is shown as well. Without limits it means nothing. */
export interface PriceRange extends Range {
  unpriced?: boolean | undefined;
}

/**
 * What a list of cards shows. Several values in one list mean "one of them", except for monster categories and
 * link arrows: a card must have all of them. The filters for copies must be true of one and the same copy, so they only find
 * cards that are owned.
 */
export interface Filter {
  text: string;
  owned: "all" | "owned" | "missing";
  // the card
  kinds: string[];
  categories: string[];
  attributes: string[];
  /** Dragon, Spellcaster ... and Quick-Play, Counter ... */
  races: string[];
  archetypes: string[];
  attack: Range;
  defense: Range;
  level: Range;
  link: Range;
  /** `LINK_ARROWS` */
  arrows: string[];
  scale: Range;
  // the printing
  /** `CardSet.id` */
  sets: string[];
  /** `Rarity.label` */
  rarities: string[];
  /** Euro */
  price: PriceRange;
  // the copy
  languages: string[];
  conditions: string[];
  /** Names; the empty name means "in no storage". */
  storages: string[];
  firstEdition: boolean | undefined;
  /** How many copies pass the filters above. */
  copies: Range;
}

export const EMPTY_FILTER: Filter = {
  text: "",
  owned: "all",
  kinds: [],
  categories: [],
  attributes: [],
  races: [],
  archetypes: [],
  attack: {},
  defense: {},
  level: {},
  link: {},
  arrows: [],
  scale: {},
  sets: [],
  rarities: [],
  price: {},
  languages: [],
  conditions: [],
  storages: [],
  firstEdition: undefined,
  copies: {},
};

type FilterKey = keyof Filter;
/** As the catalog names them, row by row as on the card. */
export const LINK_ARROWS = ["Top-Left", "Top", "Top-Right", "Left", "Right", "Bottom-Left", "Bottom", "Bottom-Right"] as const;

const LISTS = ["kinds", "categories", "attributes", "races", "archetypes", "arrows", "sets", "rarities", "languages", "conditions", "storages"] as const;
const RANGES = ["attack", "defense", "level", "link", "scale", "price", "copies"] as const;

/** Names of the filters, for chips and for "Clear ...". */
export const FILTER_LABELS: Record<Exclude<FilterKey, "text" | "owned">, string> = {
  kinds: "Card kind",
  categories: "Monster category",
  attributes: "Attribute",
  races: "Type",
  archetypes: "Archetype",
  attack: "Attack (ATK)",
  defense: "Defense (DEF)",
  level: "Level or rank",
  link: "Link rating",
  arrows: "Link arrows",
  scale: "Pendulum scale",
  sets: "Set",
  rarities: "Rarity",
  price: "Price",
  languages: "Language",
  conditions: "Condition",
  storages: "Storage",
  firstEdition: "Edition",
  copies: "Copies",
};
export type ResettableFilter = keyof typeof FILTER_LABELS;

export const isOpen = (range: Range): boolean => range.min === undefined && range.max === undefined;

/** The filters that are set, in the order of the panel. Search text and "Owned" have controls of their own. */
export function activeFilters(filter: Filter): ResettableFilter[] {
  return (Object.keys(FILTER_LABELS) as ResettableFilter[]).filter((key) => {
    const value = filter[key];
    if (Array.isArray(value)) return value.length > 0;
    return typeof value === "object" ? !isOpen(value) : value !== undefined;
  });
}

/** "Reset filters": exactly what `activeFilters` lists. Search text and "Owned" stay. */
export function resetFilters(filter: Filter): Filter {
  return { ...EMPTY_FILTER, text: filter.text, owned: filter.owned };
}

export function clearFilter(filter: Filter, key: ResettableFilter): Filter {
  return { ...filter, [key]: EMPTY_FILTER[key] };
}

/** The filter as an address, so that it survives a reload and can be shared. Unknown parameters are kept. */
export function filterToParams(filter: Filter, params = new URLSearchParams()): URLSearchParams {
  const result = new URLSearchParams(params);
  for (const key of Object.keys(EMPTY_FILTER)) result.delete(paramName(key as FilterKey));
  result.delete("unpriced");
  if (filter.text.trim()) result.set("q", filter.text);
  if (filter.owned !== "all") result.set("owned", filter.owned);
  for (const key of LISTS) for (const value of filter[key]) result.append(key, value);
  for (const key of RANGES) {
    const { min, max } = filter[key];
    if (!isOpen(filter[key])) result.set(key, `${min ?? ""}..${max ?? ""}`);
  }
  if (filter.price.unpriced && !isOpen(filter.price)) result.set("unpriced", "true");
  if (filter.firstEdition !== undefined) result.set("firstEdition", String(filter.firstEdition));
  return result;
}

const paramName = (key: FilterKey): string => (key === "text" ? "q" : key);

/** Reads an address. What makes no sense is left out instead of finding nothing. */
export function filterFromParams(params: URLSearchParams): Filter {
  const owned = params.get("owned");
  const firstEdition = params.get("firstEdition");
  const filter: Filter = {
    ...EMPTY_FILTER,
    text: params.get("q") ?? "",
    owned: owned === "owned" || owned === "missing" ? owned : "all",
    firstEdition: firstEdition === "true" ? true : firstEdition === "false" ? false : undefined,
  };
  for (const key of LISTS) filter[key] = [...new Set(params.getAll(key))];
  for (const key of RANGES) filter[key] = parseRange(params.get(key));
  if (!isOpen(filter.price) && params.get("unpriced") === "true") filter.price.unpriced = true;
  return filter;
}

function parseRange(text: string | null): Range {
  const parts = text?.match(/^(-?\d+(?:\.\d+)?)?\.\.(-?\d+(?:\.\d+)?)?$/);
  if (!parts) return {};
  return { min: limit(parts[1]), max: limit(parts[2]) };
}

const limit = (text: string | undefined): number | undefined => (text === undefined ? undefined : Number(text));

export interface Option {
  value: string;
  label: string;
  /** Found by typing as well, e.g. the set code or the short form of a rarity. */
  hint?: string | undefined;
}

/** The known words in their order, then what else occurs. */
function named(terms: { id: string; label: string }[], also: Iterable<string | null> = []): Option[] {
  const options = terms.map(({ id, label }) => ({ value: id, label }));
  const known = new Set(options.map((option) => option.value));
  const more = [...new Set(also)].filter((value): value is string => Boolean(value) && !known.has(value!));
  return [...options, ...more.toSorted().map((value) => ({ value, label: value }))];
}

/**
 * The choices of every filter. Known words come from the vocabulary, complete and in its order; what only the
 * catalog or the collection contains follows, so that nothing owned is impossible to find.
 */
export function filterOptions(library: Library): Record<(typeof LISTS)[number], Option[]> {
  const { vocabulary, cards, rarities } = library;
  const monsterTypes = new Set<string>();
  cards.race.forEach((race, card) => race && cards.kind[card] === "monster" && monsterTypes.add(race));
  const spellTrap = named(vocabulary.spell_trap_types).filter((option) => !monsterTypes.has(option.value));
  return {
    kinds: named(vocabulary.card_kinds),
    categories: named(vocabulary.monster_categories),
    attributes: named(vocabulary.attributes),
    races: [
      ...[...monsterTypes].toSorted().map((value) => ({ value, label: value })),
      ...spellTrap.map(({ value, label }) => ({ value, label: `${label} (Spell or Trap)` })),
    ],
    archetypes: [...new Set(cards.archetype)]
      .filter((name): name is string => name !== null)
      .toSorted((a, b) => a.localeCompare(b, "en"))
      .map((value) => ({ value, label: value })),
    arrows: LINK_ARROWS.map((value) => ({ value, label: value.replace("-", " ").toLowerCase().replace(/^./, (letter) => letter.toUpperCase()) })),
    sets: library.sets
      .map(({ id, name, code }) => ({ value: id, label: name, hint: code }))
      .toSorted((a, b) => a.label.localeCompare(b.label, "en", { numeric: true })),
    rarities: rarities.map((rarity) => ({ value: rarity.label, label: rarity.known ? rarityName(rarity) : `${rarity.label} (not a known rarity)`, hint: `${rarity.short} ${rarity.tiny}` })),
    languages: named(vocabulary.languages, library.languages),
    conditions: vocabulary.conditions.map(({ id, label, short }) => ({ value: id, label: `${label} (${short})`, hint: short })),
    storages: [{ value: "", label: "In no storage" }, ...library.storages.map(({ name }) => ({ value: name, label: name }))],
  };
}
