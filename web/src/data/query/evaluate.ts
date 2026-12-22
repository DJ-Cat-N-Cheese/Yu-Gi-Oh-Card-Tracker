import type { Library } from "../library";
import { type Filter, isOpen, type Range } from "./filter";
import { searchText, type ServerHits } from "./search";

export type View = "cards" | "printings";
export type SortKey = "relevance" | "name" | "newest" | "price" | "copies" | "attack" | "defense" | "level" | "rarity" | "set_code" | "added";

export interface Sort {
  key: SortKey;
  descending: boolean;
}

export const SORT_LABELS: Record<SortKey, string> = {
  relevance: "Best match",
  name: "Name",
  newest: "Release date",
  price: "Price",
  copies: "Copies",
  attack: "Attack (ATK)",
  defense: "Defense (DEF)",
  level: "Level or rank",
  rarity: "Rarity",
  set_code: "Set code",
  added: "Last scanned",
};

/** The order in which each key is most useful, used when it is chosen. */
export const sortBy = (key: SortKey): Sort => ({ key, descending: !["name", "rarity", "set_code"].includes(key) });

/** Totals of what the list shows, with the filters. */
export interface Totals {
  rows: number;
  cards: number;
  printings: number;
  copies: number;
  /** Euro cents, over copies with a price. */
  valueCents: number;
  /** Copies whose price is uncertain or only an offer; they are in the value. */
  uncertainCopies: number;
  /** Copies without any price; they are not in the value. */
  unpricedCopies: number;
}

export interface Result {
  view: View;
  /** Positions of cards or printings, in order. */
  rows: Int32Array;
  /** Copies that pass the filters, for each row. */
  copies: Int32Array;
  /** The printing whose price stands for the row: the cheapest that passes; -1 if none has a price. */
  priceOf: Int32Array;
  totals: Totals;
}

export interface Question {
  filter: Filter;
  sort: Sort;
  view: View;
  serverHits?: ServerHits | undefined;
}

const passes = (value: number | null, { min, max }: Range): boolean =>
  value !== null && (min === undefined || value >= min) && (max === undefined || value <= max);

type Test = (position: number) => boolean;

function oneOf<T>(values: readonly string[], of: (position: number) => T): Test | undefined {
  if (values.length === 0) return undefined;
  const wanted = new Set<unknown>(values);
  return (position) => wanted.has(of(position));
}

const inRange = (range: Range, of: (position: number) => number | null): Test | undefined =>
  isOpen(range) ? undefined : (position) => passes(of(position), range);

const all = (tests: (Test | undefined)[]): Test => {
  const set = tests.filter((test) => test !== undefined);
  return (position) => set.every((test) => test(position));
};

function cardTest({ cards }: Library, filter: Filter): Test {
  const { categories } = filter;
  return all([
    oneOf(filter.kinds, (card) => cards.kind[card]),
    categories.length > 0 ? (card) => categories.every((name) => cards.categories[card]!.includes(name)) : undefined,
    oneOf(filter.attributes, (card) => cards.attribute[card]),
    oneOf(filter.races, (card) => cards.race[card]),
    oneOf(filter.archetypes, (card) => cards.archetype[card]),
    inRange(filter.attack, (card) => cards.attack[card]!),
    inRange(filter.defense, (card) => cards.defense[card]!),
    inRange(filter.level, (card) => cards.level[card]!),
    inRange(filter.link, (card) => cards.link[card]!),
    inRange(filter.scale, (card) => cards.scale[card]!),
  ]);
}

function printingTest({ printings, sets, rarities }: Library, filter: Filter): Test {
  // A set is meant by its id. An address from before another set got the same code still has the bare code.
  const known = new Set(sets.map((set) => set.id));
  const wanted = new Set(filter.sets);
  const setWanted = sets.map((set) => wanted.has(set.id) || (wanted.has(set.code) && !known.has(set.code)));
  return all([
    filter.sets.length > 0 ? (printing) => setWanted[printings.set[printing]!]! : undefined,
    oneOf(filter.rarities, (printing) => rarities[printings.rarity[printing]!]!.label),
    inRange(filter.price, (printing) => (printings.cents[printing]! < 0 ? null : printings.cents[printing]! / 100)),
  ]);
}

function stackTest({ stacks, storages, conditions, languages }: Library, filter: Filter): Test | undefined {
  const { firstEdition } = filter;
  const tests = [
    oneOf(filter.languages, (stack) => languages[stacks.language[stack]!]),
    oneOf(filter.conditions, (stack) => conditions[stacks.condition[stack]!]),
    oneOf(filter.storages, (stack) => (stacks.storage[stack]! < 0 ? "" : storages[stacks.storage[stack]!]!.name)),
    firstEdition === undefined ? undefined : (stack: number) => stacks.firstEdition[stack] === firstEdition,
  ];
  return tests.some((test) => test !== undefined) ? all(tests) : undefined;
}

/** Filters, sorts and adds up. The only place with these rules; every list of cards in the app asks here. */
export function evaluate(library: Library, { filter, sort, view, serverHits }: Question): Result {
  const { cards, printings, stacks } = library;
  const cardCount = cards.id.length;
  const printingCount = printings.card.length;
  const text = searchText(library, filter.text, serverHits);
  const testCard = cardTest(library, filter);
  const testPrinting = printingTest(library, filter);
  const testStack = stackTest(library, filter);

  // Copies that pass, per printing. One copy has to pass all copy filters by itself.
  const copiesOfPrinting = new Int32Array(printingCount);
  const ownedPrinting = new Uint8Array(printingCount); // whatever the copy filters say
  stacks.printing.forEach((printing, stack) => {
    const quantity = stacks.quantity[stack]!;
    if (quantity > 0) ownedPrinting[printing] = 1;
    if (!testStack || testStack(stack)) copiesOfPrinting[printing]! += quantity;
  });

  // Printings that pass; a card passes if one of its printings does.
  const passesPrinting = new Uint8Array(printingCount);
  const copiesOfCard = new Int32Array(cardCount);
  const ownedCard = new Uint8Array(cardCount);
  const passesCard = new Uint8Array(cardCount);
  const priceOfCard = new Int32Array(cardCount).fill(-1);
  const cardOk = new Uint8Array(cardCount);
  for (let card = 0; card < cardCount; card++) {
    cardOk[card] = (!text || text.score[card]! > 0) && testCard(card) ? 1 : 0;
  }
  for (let printing = 0; printing < printingCount; printing++) {
    const card = printings.card[printing]!;
    if (!cardOk[card] || (text?.printings && !text.printings[printing]) || !testPrinting(printing)) continue;
    if (testStack && copiesOfPrinting[printing] === 0) continue;
    passesPrinting[printing] = 1;
    passesCard[card] = 1;
    copiesOfCard[card]! += copiesOfPrinting[printing]!;
    if (ownedPrinting[printing]) ownedCard[card] = 1;
    const cents = printings.cents[printing]!;
    const best = priceOfCard[card]!;
    if (cents >= 0 && (best < 0 || cents < printings.cents[best]!)) priceOfCard[card] = printing;
  }
  // A card without any printing in the catalog still is a card, unless a printing or a copy is asked for.
  const asksForPrinting = filter.sets.length > 0 || filter.rarities.length > 0 || !isOpen(filter.price) || testStack !== undefined;
  if (!asksForPrinting) {
    for (let card = 0; card < cardCount; card++) if (cardOk[card] && (!text || text.wholeCard[card])) passesCard[card] = 1;
  }

  const byCard = view === "cards";
  const copiesOf = byCard ? copiesOfCard : copiesOfPrinting;
  const passesRow = byCard ? passesCard : passesPrinting;
  const owned = byCard ? ownedCard : ownedPrinting;
  const kept: number[] = [];
  for (let row = 0; row < passesRow.length; row++) {
    if (!passesRow[row]) continue;
    if (filter.owned === "owned" && !owned[row]) continue;
    if (filter.owned === "missing" && owned[row]) continue;
    if (!isOpen(filter.copies) && !passes(copiesOf[row]!, filter.copies)) continue;
    kept.push(row);
  }

  const rows = Int32Array.from(kept.toSorted(comparison(library, sort, view, { passesPrinting, copiesOf, priceOfCard, score: text?.score })));
  const listed = new Uint8Array(passesRow.length);
  for (const row of rows) listed[row] = 1;
  return {
    view,
    rows,
    copies: rows.map((row) => copiesOf[row]!),
    priceOf: rows.map((row) => (byCard ? priceOfCard[row]! : printings.cents[row]! < 0 ? -1 : row)),
    totals: totalsOf(library, rows.length, copiesOfPrinting, (printing) =>
      passesPrinting[printing] === 1 && listed[byCard ? printings.card[printing]! : printing] === 1),
  };
}

function totalsOf({ printings }: Library, rows: number, copiesOfPrinting: Int32Array, isListed: Test): Totals {
  const totals: Totals = { rows, cards: 0, printings: 0, copies: 0, valueCents: 0, uncertainCopies: 0, unpricedCopies: 0 };
  const seen = new Set<number>();
  copiesOfPrinting.forEach((copies, printing) => {
    if (!isListed(printing)) return;
    totals.printings++;
    seen.add(printings.card[printing]!);
    totals.copies += copies;
    const cents = printings.cents[printing]!;
    if (cents < 0) totals.unpricedCopies += copies;
    else {
      totals.valueCents += cents * copies;
      if (["low", "offer_only"].includes(printings.priceState[printing]!)) totals.uncertainCopies += copies;
    }
  });
  totals.cards = seen.size;
  return totals;
}

interface Columns {
  passesPrinting: Uint8Array;
  copiesOf: Int32Array;
  priceOfCard: Int32Array;
  score: Float32Array | undefined;
}

/** Rows without a value come last in both directions; equal ones by name, then in the order of the catalog. */
function comparison(library: Library, { key, descending }: Sort, view: View, columns: Columns): (a: number, b: number) => number {
  const { cards, printings } = library;
  const cardOfRow = view === "cards" ? (row: number) => row : (row: number) => printings.card[row]!;
  const byName = (a: number, b: number) => cards.nameRank[cardOfRow(a)]! - cards.nameRank[cardOfRow(b)]! || a - b;
  const direction = descending ? -1 : 1;
  if (key === "name") return (a, b) => direction * (cards.nameRank[cardOfRow(a)]! - cards.nameRank[cardOfRow(b)]!) || a - b;
  const value = sortValues(library, key, view, columns);
  return (a, b) => {
    const left = value(a);
    const right = value(b);
    if (left === null || right === null) return left === right ? byName(a, b) : left === null ? 1 : -1;
    if (left === right) return byName(a, b);
    return left < right ? -direction : direction;
  };
}

type SortValue = number | string | null;

function sortValues(library: Library, key: Exclude<SortKey, "name">, view: View, columns: Columns): (row: number) => SortValue {
  const { cards, printings, sets, stacks } = library;
  const { passesPrinting, copiesOf, priceOfCard, score } = columns;
  const ofCard = (column: (number | null)[]) => (view === "cards" ? (card: number) => column[card]! : (row: number) => column[printings.card[row]!]!);

  /** The value of a printing; for a card the best of those that pass. */
  function best(value: (printing: number) => SortValue, better: (a: string | number, b: string | number) => boolean): (row: number) => SortValue {
    if (view === "printings") return value;
    const ofCards: SortValue[] = Array.from(cards.id, () => null);
    printings.card.forEach((card, printing) => {
      if (!passesPrinting[printing]) return;
      const own = value(printing);
      const now = ofCards[card]!;
      if (own !== null && (now === null || better(own, now))) ofCards[card] = own;
    });
    return (row) => ofCards[row]!;
  }

  switch (key) {
    case "relevance":
      return (row) => score?.[view === "cards" ? row : printings.card[row]!] ?? null;
    case "copies":
      return (row) => copiesOf[row]!;
    case "attack":
      return ofCard(cards.attack);
    case "defense":
      return ofCard(cards.defense);
    case "level":
      return ofCard(cards.level);
    case "price":
      return (row) => {
        const printing = view === "cards" ? priceOfCard[row]! : row;
        return printing < 0 || printings.cents[printing]! < 0 ? null : printings.cents[printing]!;
      };
    case "newest":
      return best((printing) => {
        const set = sets[printings.set[printing]!]!;
        return set.released ?? set.codeReleased;
      }, (a, b) => a > b);
    case "rarity":
      return best((printing) => printings.rarity[printing]!, (a, b) => a < b);
    case "set_code":
      return best((printing) => printings.code[printing]!, (a, b) => a < b);
    case "added": {
      const latest = new Map<number, string>();
      stacks.printing.forEach((printing, stack) => {
        const added = stacks.added[stack];
        if (added && added > (latest.get(printing) ?? "")) latest.set(printing, added);
      });
      return best((printing) => latest.get(printing) ?? null, (a, b) => a > b);
    }
  }
}

const grouped = (value: number): string => value.toLocaleString("en-US");

/** `1 to 40 of 1,250`, or a plain sentence for an empty list. */
export function positionText(first: number, last: number, total: number): string {
  if (total === 0) return "Nothing found";
  return `${grouped(first)} to ${grouped(last)} of ${grouped(total)}`;
}

/** Keeps a place in a list that got shorter: the last page instead of an empty one. */
export function keepPage(page: number, pageSize: number, total: number): number {
  return Math.min(Math.max(1, page), Math.max(1, Math.ceil(total / pageSize)));
}
