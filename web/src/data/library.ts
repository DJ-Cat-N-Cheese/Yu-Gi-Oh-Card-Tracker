import type { components } from "../api/schema";
import { ownSetPicture, type PrintingName, printingId, setPicture } from "./addresses";
import { NO_PRICE, type PriceValue } from "./money";
import { type Regions, withoutRegion } from "./setCodes";
import { fold } from "./text";

type Schemas = components["schemas"];
export type Vocabulary = Schemas["Vocabulary"];

export interface Rarity {
  /** The full name. */
  label: string;
  /** The form in data, `PS`. To find it, not to show it. */
  short: string;
  /** What a badge says: words, `Platinum Secret`, or one of `C`, `R`, `SR`, `UR` and `ScR`. */
  badge: string;
  /** The same where words have no room, `PlScR`. */
  tiny: string;
  /** False for entries of the catalog that name no rarity, such as `New`. */
  known: boolean;
}

/** A rarity that is not in the vocabulary, or while that is loading. */
export const rarityNamed = (name: string, known = false): Rarity => ({ label: name, short: name, badge: name, tiny: name, known });

/** For filters and forms: the full name, with the short form behind it if the stamps show that. */
export const rarityName = ({ label, short, badge, known }: Rarity): string => (known && short === badge && short !== label ? `${label} (${short})` : label);

/** The stamp says the rarity in words, so nothing beside it has to. */
export const saysItself = ({ short, badge }: Rarity): boolean => badge !== short;

export type SetProduct = components["schemas"]["CatalogProduct"];

export interface CardSet {
  /** Stable for addresses: the code, with the name if several sets share it. */
  id: string;
  code: string;
  name: string;
  released: string | null;
  codeReleased: string | null;
  /** Its address. Whether there is one shows when it is asked for; null if only another set of the code is known. */
  picture: string | null;
  /** What Yugipedia and the others call it; `name` can be corrected. */
  sourceName: string;
  /** Its sealed products. What they cost comes from `productsOfSetQuery`. */
  products: readonly SetProduct[];
}

/** Items grouped by a number: those of group `g` are `items[start[g]]` up to before `items[start[g + 1]]`. */
export interface Groups {
  start: Int32Array;
  items: Int32Array;
}

/**
 * The catalog joined with one collection, as columns. A card, printing or stack is a position in its columns. A
 * position is only valid for this one library: after any change, here or elsewhere, a new one is built, and there the
 * same position can be another card. What is kept (state, keys, addresses) is a name: `cards.id`, `idOfPrinting`,
 * `entryOf`.
 * Copies whose card or printing the catalog does not know get a card or printing of their own at the end, so
 * nothing the owner has can be missing from a list or a total.
 */
export interface Library {
  /** The version of the catalog, for what is loaded beside it in the same order (`textsQuery`). */
  version: string;
  vocabulary: Vocabulary;
  rarities: Rarity[];
  sets: CardSet[];
  storages: Schemas["CompactStorage"][];
  conditions: string[];
  languages: string[];
  cards: {
    id: number[];
    name: string[];
    folded: string[];
    /** Position in alphabetical order. */
    nameRank: Int32Array;
    type: string[];
    kind: string[];
    categories: readonly string[][];
    race: (string | null)[];
    attribute: (string | null)[];
    archetype: (string | null)[];
    foldedArchetype: string[];
    level: (number | null)[];
    link: (number | null)[];
    /** The link arrows: `Top-Left`, `Top` ... */
    arrows: readonly (readonly string[])[];
    scale: (number | null)[];
    /** -1 is a question mark on the card. */
    attack: (number | null)[];
    defense: (number | null)[];
    images: number[][];
  };
  printings: {
    /** So many are in the catalog. Those after them only have copies in the collection. */
    listed: number;
    card: Int32Array;
    set: Int32Array;
    rarity: Int32Array;
    code: string[];
    image: (number | null)[];
    /** Euro cents; -1 without a price. */
    cents: Int32Array;
    priceState: Schemas["CatalogPrices"]["states"];
    priceDate: (string | null)[];
  };
  stacks: {
    printing: Int32Array;
    quantity: Float64Array; // a file can hold more than 32 bits count
    condition: Int32Array;
    language: Int32Array;
    storage: Int32Array; // -1 without one
    firstEdition: boolean[];
    position: (string | null)[];
    paidCents: (number | null)[];
    bought: (string | null)[];
    added: (string | null)[];
    /** As stored; the printing may be listed under another region. */
    code: string[];
    /** Where `code` shows one that was corrected in the card catalog: the one that is stored. */
    formerCode?: (string | null)[];
  };
  /** What the stacks were read from; a stack is a row of it. Undefined without a collection. */
  collection: Schemas["CompactCollection"] | undefined;
  /** loading and failed: `printings` has no prices, which says nothing about them. */
  prices: "loading" | "there" | "failed";
  printingsOfCard: Groups;
  stacksOfPrinting: Groups;
  /** The card with this passcode. Alternate artworks have passcodes of their own and mean the same card. */
  cardOf: ReadonlyMap<number, number>;
}

export function groupBy(keys: Int32Array, count: number): Groups {
  const start = new Int32Array(count + 1);
  for (const key of keys) start[key + 1]!++;
  for (let group = 0; group < count; group++) start[group + 1]! += start[group]!;
  const next = start.slice();
  const items = new Int32Array(keys.length);
  keys.forEach((key, item) => {
    items[next[key]!++] = item;
  });
  return { start, items };
}

export function groupOf(groups: Groups, group: number): Int32Array {
  return groups.items.subarray(groups.start[group], groups.start[group + 1]);
}

export interface Sources {
  cards: Schemas["CatalogCards"];
  printings: Schemas["CatalogPrintings"];
  vocabulary: Vocabulary;
  prices?: Schemas["CatalogPrices"] | "failed" | undefined;
  collection?: Schemas["CompactCollection"] | undefined;
}

/** What the catalog alone gives; kept while collections and prices change. */
interface CatalogPart {
  cards: Library["cards"];
  cardOf: Map<number, number>;
  sets: CardSet[];
  rarities: RarityTable;
  rarityOf: Int32Array;
  /** Printings by card, code without region, and rarity. */
  printingOf: Map<string, number[]>;
}

class RarityTable {
  readonly list: Rarity[] = [];
  private readonly byName = new Map<string, number>();

  constructor(vocabulary: Vocabulary) {
    for (const { label, short, badge, tiny, aliases, id } of vocabulary.rarities) {
      const number = this.list.push({ label, short, badge, tiny, known: true }) - 1;
      for (const name of [id, label, ...aliases]) this.byName.set(name.toLowerCase(), number);
    }
  }

  /** The rarity with this name in any case or known spelling; an unknown name is added as such. */
  number(name: string): number {
    const key = name.trim().toLowerCase();
    let number = this.byName.get(key);
    if (number === undefined) {
      number = this.list.push(rarityNamed(name.trim() || "Not given")) - 1;
      this.byName.set(key, number);
    }
    return number;
  }

  copy(vocabulary: Vocabulary): RarityTable {
    const table = new RarityTable(vocabulary);
    for (const rarity of this.list.slice(table.list.length)) table.number(rarity.label);
    return table;
  }
}

const collator = new Intl.Collator("en", { sensitivity: "base", numeric: true });

function ranks(names: string[]): Int32Array {
  const rank = new Int32Array(names.length);
  names
    .map((_, card) => card)
    .toSorted((a, b) => collator.compare(names[a]!, names[b]!) || a - b)
    .forEach((card, position) => (rank[card] = position));
  return rank;
}

const printingKey = (card: number, code: string, rarity: number, regions: Regions): string =>
  `${card}|${withoutRegion(code.toUpperCase(), regions)}|${rarity}`;

const word = (words: string[], numbers: (number | null)[]) => numbers.map((number) => (number === null ? null : words[number]!));

function catalogPart({ cards, printings, vocabulary }: Pick<Sources, "cards" | "printings" | "vocabulary">): CatalogPart {
  const archetype = word(cards.archetypes, cards.archetype);
  const cardOf = new Map<number, number>();
  cards.images.forEach((images, card) => {
    for (const image of images) if (!cardOf.has(image)) cardOf.set(image, card);
  });
  cards.id.forEach((id, card) => cardOf.set(id, card)); // a card's own passcode wins

  const sharedCodes = new Set<string>();
  const seen = new Set<string>();
  for (const { code } of printings.sets) (seen.has(code) ? sharedCodes : seen).add(code);
  const sets = printings.sets.map(({ code, name, released, code_released, picture, cover, source_name, products }) => ({
    id: sharedCodes.has(code) || code === "" ? `${code}:${name}` : code,
    code,
    name,
    released: released ?? null,
    codeReleased: code_released ?? null,
    picture: picture ? ownSetPicture(picture) : cover ? setPicture(cover) : null,
    sourceName: source_name ?? name,
    products: products ?? [],
  }));

  const rarities = new RarityTable(vocabulary);
  const numbers = printings.rarities.map((name) => rarities.number(name));
  const rarityOf = Int32Array.from(printings.rarity, (number) => numbers[number]!);
  const printingOf = new Map<string, number[]>();
  printings.card.forEach((card, printing) => {
    const key = printingKey(card, printings.code[printing]!, rarityOf[printing]!, vocabulary.regions);
    const same = printingOf.get(key);
    if (same) same.push(printing);
    else printingOf.set(key, [printing]);
  });

  return {
    cardOf,
    sets,
    rarities,
    rarityOf,
    printingOf,
    cards: {
      id: cards.id,
      name: cards.name,
      folded: cards.name.map(fold),
      nameRank: ranks(cards.name),
      type: cards.type.map((type) => cards.types[type]!),
      kind: cards.type.map((type) => cards.kinds[type]!),
      categories: cards.categories.map((set) => cards.category_sets[set]!),
      race: word(cards.races, cards.race),
      attribute: word(cards.attributes, cards.attribute),
      archetype,
      foldedArchetype: archetype.map((name) => (name ? fold(name) : "")),
      level: cards.level,
      link: cards.link,
      arrows: cards.arrows.map((set) => (set === null ? NO_ARROWS : cards.arrow_sets[set]!)),
      scale: cards.scale,
      attack: cards.attack,
      defense: cards.defense,
      images: cards.images,
    },
  };
}

const NO_ARROWS: readonly string[] = [];

let lastPart: { cards: unknown; printings: unknown; vocabulary: unknown; part: CatalogPart } | undefined;

function keptCatalogPart(sources: Sources): CatalogPart {
  const { cards, printings, vocabulary } = sources;
  if (lastPart?.cards !== cards || lastPart.printings !== printings || lastPart.vocabulary !== vocabulary) {
    lastPart = { cards, printings, vocabulary, part: catalogPart(sources) };
  }
  return lastPart.part;
}

export function buildLibrary(sources: Sources): Library {
  const { cards, printings, vocabulary, collection } = sources;
  // Prices are listed by printing, so those of another catalog would land on the wrong cards.
  const prices = sources.prices !== "failed" && sources.prices?.catalog === printings.version ? sources.prices : undefined;
  const part = keptCatalogPart(sources);
  const rarities = part.rarities.copy(vocabulary);
  const sets = [...part.sets];
  const cardOf = new Map(part.cardOf);
  const extraCards: { id: number; name: string }[] = [];
  const extra = { card: [] as number[], set: [] as number[], rarity: [] as number[], code: [] as string[], image: [] as (number | null)[] };
  const extraOf = new Map<string, number>();

  function cardFor(id: number, name: string): number {
    let card = cardOf.get(id);
    if (card === undefined) {
      card = cards.id.length + extraCards.push({ id, name }) - 1;
      cardOf.set(id, card);
    }
    return card;
  }

  function setFor(code: string): number {
    const found = sets.findIndex((set) => set.code === code);
    return found >= 0 ? found : sets.push({ id: code, code, name: code || "No set code", released: null, codeReleased: null, picture: null, sourceName: code, products: [] }) - 1;
  }

  /** The printing of a stack: same card, number and rarity; then the same artwork, then the same region. */
  function printingFor(card: number, code: string, rarity: number, image: number | null): number {
    const key = printingKey(card, code, rarity, vocabulary.regions);
    const mainImage = cards.images[card]?.[0] ?? null;
    let best = -1;
    let bestScore = -1;
    for (const printing of part.printingOf.get(key) ?? []) {
      const own = printings.image[printing] ?? null;
      const sameArt = image === own || (own === null && image === mainImage) || (image === null && own === mainImage);
      if (!sameArt && own !== null && image !== null) continue; // another artwork is another printing
      const score = (sameArt ? 2 : 0) + (printings.code[printing] === code ? 1 : 0);
      if (score > bestScore) [best, bestScore] = [printing, score];
    }
    if (best >= 0) return best;
    const extraKey = `${key}|${image ?? ""}`;
    let printing = extraOf.get(extraKey);
    if (printing === undefined) {
      printing = printings.card.length + extra.card.push(card) - 1;
      extra.set.push(setFor(code.split("-", 1)[0]!.toUpperCase()));
      extra.rarity.push(rarity);
      extra.code.push(code);
      extra.image.push(image);
      extraOf.set(extraKey, printing);
    }
    return printing;
  }

  // Older files write some languages in small letters; they are the same language.
  const languages = [...new Set((collection?.languages ?? []).map((name) => name.toUpperCase()))];
  const languageOf = (collection?.languages ?? []).map((name) => languages.indexOf(name.toUpperCase()));

  const stackPrintings: number[] = [];
  const entries = collection?.entries;
  if (collection && entries) {
    const rarityNumbers = collection.rarities.map((name) => rarities.number(name));
    entries.card_id.forEach((id, stack) => {
      const card = cardFor(id, collection.names[id] ?? `Card ${id}`);
      stackPrintings.push(printingFor(card, entries.set_code[stack]!, rarityNumbers[entries.rarity[stack]!]!, entries.image_id[stack] ?? null));
    });
  }

  const extraPrintings = extra.card.length;
  // A printing that the catalog does not list has the price of its card, code and rarity, as in Money: of a listed one
  // with another artwork, or one that the server names beside them.
  const unlisted = prices?.unlisted;
  // Its rows by code, so that each price is found without a search through all of them.
  const unlistedOf = new Map<string, number[]>();
  unlisted?.code.forEach((code, row) => {
    const rows = unlistedOf.get(code);
    if (rows) rows.push(row);
    else unlistedOf.set(code, [row]);
  });
  const priceOfExtra = extra.card.map((card, at) => {
    const is = (code: string, rarity: number) => code === extra.code[at] && rarity === extra.rarity[at];
    const listed = part.printingOf.get(printingKey(card, extra.code[at]!, extra.rarity[at]!, vocabulary.regions))
      ?.find((printing) => is(printings.code[printing]!, part.rarityOf[printing]!) && (prices?.cents[printing] ?? null) !== null);
    if (listed !== undefined) return { cents: prices!.cents[listed]!, state: prices!.state[listed]!, date: prices!.date[listed] ?? null };
    const id = card < cards.id.length ? cards.id[card] : extraCards[card - cards.id.length]!.id;
    const found = unlistedOf.get(extra.code[at]!)?.find((row) => cardOf.get(unlisted!.card_id[row]!) === cardOf.get(id!) && rarities.number(unlisted!.rarity[row]!) === extra.rarity[at]) ?? -1;
    return found < 0 ? undefined : { cents: unlisted!.cents[found]!, state: unlisted!.state[found]!, date: unlisted!.date[found] ?? null };
  });
  const ofPrinting = <T,>(listed: (printing: number) => T, ofExtra: (price: NonNullable<(typeof priceOfExtra)[number]>) => T, none: T) =>
    (printing: number): T => {
      if (printing < printings.card.length) return listed(printing);
      const price = priceOfExtra[printing - printings.card.length];
      return price ? ofExtra(price) : none;
    };

  // Copies of another code than their printing, such as German ones, can have a price of their own, stated for them. A
  // printing has one price here: it is theirs if every copy of it has that one.
  const ownPrice = new Map<number, number | null>(); // printing -> row in ``unlisted``; null: its copies differ
  entries?.card_id.forEach((id, stack) => {
    const printing = stackPrintings[stack]!;
    const code = entries.set_code[stack]!;
    const rarity = rarities.number(collection!.rarities[entries.rarity[stack]!]!);
    const row = code === printings.code[printing] || printing >= printings.card.length ? -1
      : unlistedOf.get(code)?.find((at) => unlisted!.card_id[at] === id && rarities.number(unlisted!.rarity[at]!) === rarity) ?? -1;
    const found = row < 0 || unlisted!.cents[row] === prices!.cents[printing] ? null : row;
    const before = ownPrice.get(printing);
    ownPrice.set(printing, before === undefined || (before !== null && found !== null && unlisted!.cents[before] === unlisted!.cents[found]) ? found : null);
  });
  const ofCopies = <T,>(printing: number, listed: T, own: (row: number) => T): T => {
    const row = ownPrice.get(printing);
    return row === undefined || row === null ? listed : own(row);
  };

  const stackPrinting = Int32Array.from(stackPrintings);
  const cardColumn = Int32Array.from([...printings.card, ...extra.card]);
  return {
    version: printings.version,
    vocabulary,
    rarities: rarities.list,
    sets,
    storages: collection?.storages ?? [],
    conditions: collection?.conditions ?? [],
    languages,
    cards: extraCards.length > 0 ? withExtraCards(part.cards, extraCards) : part.cards,
    printings: {
      listed: printings.card.length,
      card: cardColumn,
      set: Int32Array.from([...printings.set, ...extra.set]),
      rarity: Int32Array.from([...part.rarityOf, ...extra.rarity]),
      code: [...printings.code, ...extra.code],
      image: [...printings.image, ...extra.image],
      cents: Int32Array.from(cardColumn, (_, printing) => ofPrinting((at) => ofCopies(at, prices?.cents[at] ?? -1, (row) => unlisted!.cents[row]!), ({ cents }) => cents, -1)(printing)),
      priceState: Array.from(cardColumn, (_, printing) => prices?.states[ofPrinting((at) => ofCopies(at, prices.state[at] ?? 0, (row) => unlisted!.state[row]!), ({ state }) => state, 0)(printing)] ?? "none"),
      priceDate: Array.from(cardColumn, (_, printing) => prices?.dates[ofPrinting((at) => ofCopies(at, prices.date[at] ?? -1, (row) => unlisted!.date[row] ?? -1), ({ date }) => date ?? -1, -1)(printing)] ?? null),
    },
    stacks: {
      printing: stackPrinting,
      quantity: Float64Array.from(entries?.quantity ?? []),
      condition: Int32Array.from(entries?.condition ?? []),
      language: Int32Array.from(entries?.language ?? [], (language) => languageOf[language]!),
      storage: Int32Array.from(entries?.storage ?? [], (storage) => storage ?? -1),
      firstEdition: entries?.first_edition ?? [],
      position: entries?.position ?? [],
      paidCents: entries?.paid_cents ?? [],
      bought: entries?.bought ?? [],
      added: entries?.added ?? [],
      code: entries?.set_code ?? [],
      formerCode: entries?.variant_id.map((id) => collection?.former_codes?.[id] ?? null) ?? [],
    },
    collection,
    prices: prices ? "there" : sources.prices === "failed" ? "failed" : "loading",
    printingsOfCard: groupBy(cardColumn, cards.id.length + extraCards.length),
    stacksOfPrinting: groupBy(stackPrinting, printings.card.length + extraPrintings),
    cardOf,
  };
}

function withExtraCards(cards: Library["cards"], extra: { id: number; name: string }[]): Library["cards"] {
  const name = [...cards.name, ...extra.map((card) => card.name)];
  const none = extra.map(() => null);
  return {
    id: [...cards.id, ...extra.map((card) => card.id)],
    name,
    folded: name.map(fold),
    nameRank: ranks(name),
    type: [...cards.type, ...extra.map(() => "")],
    kind: [...cards.kind, ...extra.map(() => "")],
    categories: [...cards.categories, ...extra.map(() => [])],
    race: [...cards.race, ...none],
    attribute: [...cards.attribute, ...none],
    archetype: [...cards.archetype, ...none],
    foldedArchetype: [...cards.foldedArchetype, ...extra.map(() => "")],
    level: [...cards.level, ...none],
    link: [...cards.link, ...none],
    arrows: [...cards.arrows, ...extra.map(() => NO_ARROWS)],
    scale: [...cards.scale, ...none],
    attack: [...cards.attack, ...none],
    defense: [...cards.defense, ...none],
    images: [...cards.images, ...extra.map((card) => [card.id])],
  };
}

/** Copies of a printing, all stacks together. */
export function copiesOf(library: Library, printing: number): number {
  let copies = 0;
  for (const stack of groupOf(library.stacksOfPrinting, printing)) copies += library.stacks.quantity[stack]!;
  return copies;
}

/** How the address of a card's page names a printing. */
export function printingName({ printings, rarities }: Library, printing: number): PrintingName {
  return { code: printings.code[printing]!, rarity: rarities[printings.rarity[printing]!]!.label, image: printings.image[printing] ?? null };
}

/** The catalog does not have it, or not its rarity. The server stores copies of it only if the request says that it is meant. */
export const isMissing = ({ printings, rarities }: Library, printing: number): boolean => printing >= printings.listed || !rarities[printings.rarity[printing]!]!.known;

/** Names a printing for as long as it exists, whatever its position is by then. */
export const idOfPrinting = (library: Library, printing: number): string => printingId(printingName(library, printing));

/** Where the printing with this id is now; undefined if the card no longer has it. */
export const printingWithId = (library: Library, card: number, id: string): number | undefined =>
  groupOf(library.printingsOfCard, card).find((printing) => idOfPrinting(library, printing) === id);

/** The price of a printing as every part of the app shows it; undefined while prices are loading. -1: no printing. */
export function printingPrice({ prices, printings }: Library, printing: number): PriceValue | undefined {
  if (prices === "loading") return undefined;
  const cents = printings.cents[printing] ?? -1;
  if (cents < 0) return NO_PRICE;
  return { amount: cents / 100, currency: "EUR", state: printings.priceState[printing]!, date: printings.priceDate[printing]! };
}

/** What makes some copies different from others of the same printing. */
export interface CopyTraits {
  language: { id: string; label: string };
  condition: { id: string; label: string; short: string };
  firstEdition: boolean;
  /** The set code says that it was only printed as Limited Edition. */
  limited?: boolean;
  /** Undefined where it was not asked for, null for a copy in no storage. */
  storage?: string | null;
  position?: string | null;
}

const limitedRules = new WeakMap<Vocabulary, RegExp[]>();

/** Whether cards with this set code were only printed as Limited Edition. False where the code does not say it. */
export function isLimited(vocabulary: Vocabulary, code: string): boolean {
  let rules = limitedRules.get(vocabulary);
  if (!rules) limitedRules.set(vocabulary, (rules = vocabulary.limited_editions.map((rule) => new RegExp(rule))));
  return rules.some((rule) => rule.test(code.toUpperCase()));
}

/** Names a stack to the server, exactly as it is stored, and says how many copies the page shows. */
export function entryOf({ collection, stacks }: Library, stack: number): Schemas["EntryRefModel"] {
  const { entries, conditions, languages, storages } = collection!;
  const storage = entries.storage[stack] ?? null;
  return {
    card_id: entries.card_id[stack]!,
    variant_id: entries.variant_id[stack]!,
    condition: conditions[entries.condition[stack]!] as Schemas["EntryRefModel"]["condition"],
    language: languages[entries.language[stack]!]!,
    first_edition: entries.first_edition[stack]!,
    storage_location: storage === null ? null : storages[storage]!.name,
    storage_position: entries.position[stack] ?? null,
    expected_quantity: stacks.quantity[stack]!,
  };
}

export function traitsOf({ stacks, vocabulary, languages, conditions, storages }: Library, stack: number): CopyTraits {
  const language = languages[stacks.language[stack]!]!;
  const condition = conditions[stacks.condition[stack]!]!;
  return {
    language: vocabulary.languages.find(({ id }) => id === language) ?? { id: language, label: language },
    condition: vocabulary.conditions.find(({ id }) => id === condition) ?? { id: condition, label: condition, short: condition },
    firstEdition: stacks.firstEdition[stack]!,
    limited: isLimited(vocabulary, stacks.code[stack]!),
    storage: storages[stacks.storage[stack]!]?.name ?? null,
    position: stacks.position[stack]!,
  };
}
