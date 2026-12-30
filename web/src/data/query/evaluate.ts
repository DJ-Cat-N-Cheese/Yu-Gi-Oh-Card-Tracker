import { type Library, printingPrice } from "../library";
import { type PriceValue, type TotalValue, ValueSum } from "../money";
import { type Filter, isOpen, type Range } from "./filter";
import type { components } from "../../api/schema";
import { searchText, type ServerHits } from "./search";

type LastChanges = components["schemas"]["LastChanges"];
/** What a row is: a card, a printing, or a stack of equal copies (one language, condition, edition and storage). */
export type View = "cards" | "printings" | "stacks";
export type SortKey = "relevance" | "name" | "newest" | "price" | "copies" | "attack" | "defense" | "level" | "rarity" | "set_code" | "changed" | "added" | "printings";

export interface Sort {
  key: SortKey;
  descending: boolean;
}

export const SORT_LABELS: Record<SortKey, string> = {
  relevance: "Best match",
  name: "Name",
  changed: "Newest",
  newest: "Release date",
  price: "Price",
  copies: "Copies",
  attack: "Attack (ATK)",
  defense: "Defense (DEF)",
  level: "Level or rank",
  rarity: "Rarity",
  set_code: "Set code",
  added: "Last scanned",
  printings: "Most printings",
};
/** For what somebody owns; the number of printings orders only the catalog. */
export const COLLECTION_SORTS = (Object.keys(SORT_LABELS) as SortKey[]).filter((key) => key !== "printings");

/** The order in which each key is most useful, used when it is chosen. */
export const sortBy = (key: SortKey): Sort => ({ key, descending: !["name", "rarity", "set_code"].includes(key) });

/** Totals of what the list shows, with the filters. */
export interface Totals {
  rows: number;
  /** How many rows the view of cards and the view of printings have, whichever of them is shown. */
  cards: number;
  printings: number;
  copies: number;
  value: TotalValue;
}

export interface Result {
  view: View;
  /** The rows in order. Each column below has one place per row. */
  card: Int32Array;
  /** The printing of the row. In the view of cards the one whose price is shown; -1 if there is no price. */
  printing: Int32Array;
  /** The stack of the row in the view of stacks; -1 for a printing without copies, and in the other views. */
  stack: Int32Array;
  /** Copies that pass the filters. */
  copies: Float64Array;
  /** 1 if the price is the lowest of several different ones. */
  from: Uint8Array;
  totals: Totals;
}

export interface Question {
  filter: Filter;
  sort: Sort;
  view: View;
  serverHits?: ServerHits | undefined;
  /** The text may also name a storage. Only for the whole collection: in a storage its own name would find everything. */
  places?: boolean;
  /** For the order "changed": see `lastChangesQuery`. Without it nothing has a time. */
  lastChanges?: LastChanges | undefined;
}

const euros = (cents: number): number | null => (cents < 0 ? null : cents / 100);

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
  const { categories, arrows } = filter;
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
    arrows.length > 0 ? (card) => arrows.every((name) => cards.arrows[card]!.includes(name)) : undefined,
    inRange(filter.scale, (card) => cards.scale[card]!),
  ]);
}

/** While prices are loading nothing counts as "without a price". */
function priceTest({ printings, prices }: Library, { price }: Filter): Test | undefined {
  const unpriced = price.unpriced === true && prices === "there";
  return isOpen(price) ? undefined : (printing) => {
    const amount = euros(printings.cents[printing] ?? -1);
    return amount === null ? unpriced : passes(amount, price);
  };
}

function printingTest(library: Library, filter: Filter, withPrice: boolean): Test {
  const { printings, sets, rarities } = library;
  // A set is meant by its id. An address from before another set got the same code still has the bare code.
  const known = new Set(sets.map((set) => set.id));
  const wanted = new Set(filter.sets);
  const setWanted = sets.map((set) => wanted.has(set.id) || (wanted.has(set.code) && !known.has(set.code)));
  return all([
    filter.sets.length > 0 ? (printing) => setWanted[printings.set[printing]!]! : undefined,
    oneOf(filter.rarities, (printing) => rarities[printings.rarity[printing]!]!.label),
    withPrice ? priceTest(library, filter) : undefined,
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

/**
 * Filters, sorts and adds up. The only place with these rules; every list of cards in the app asks here.
 *
 * The price of a card: the cheapest printing the owner has, of those that pass the filters. Only a card without
 * such a copy shows the cheapest printing there is. It is shown, sorted and filtered by this one number.
 */
export function evaluate(library: Library, { filter, sort, view, serverHits, lastChanges, places = false }: Question): Result {
  const { printings } = library;
  const text = searchText(library, filter.text, serverHits, places);
  const { kept, rows, passesPrinting, copiesOf, copiesOfPrinting, prices } = passing(library, filter, view, text);
  const byCard = view === "cards";
  const order = Int32Array.from(kept.toSorted(comparison(library, sort, { rows, passesPrinting, copiesOf, prices, score: text?.score, lastChanges })));
  // The copies of the rows, per printing.
  const listed = new Uint8Array(printings.card.length);
  let copies = copiesOfPrinting;
  if (byCard) {
    const listedCard = new Uint8Array(library.cards.id.length);
    for (const card of order) listedCard[card] = 1;
    printings.card.forEach((card, printing) => (listed[printing] = passesPrinting[printing]! & listedCard[card]!));
  } else {
    copies = new Float64Array(printings.card.length);
    for (const row of order) {
      const printing = rows.printingOfRow(row);
      listed[printing] = 1;
      copies[printing]! += copiesOf[row] ?? 0;
    }
  }
  const countOf = (other: View) => (other === view ? order.length : passing(library, filter, other, text).kept.length);
  return {
    view,
    card: order.map(rows.cardOfRow),
    printing: order.map((row) => prices?.printing[row] ?? rows.printingOfRow(row)),
    stack: order.map(rows.stackOfRow),
    copies: Float64Array.from(order, (row) => copiesOf[row] ?? 0),
    from: Uint8Array.from(order, (row) => prices?.differ[row] ?? 0),
    totals: { rows: order.length, cards: countOf("cards"), printings: countOf("printings"), ...totalsOf(library, copies, listed) },
  };
}

interface Passing {
  /** The rows that pass, in no order. */
  kept: number[];
  rows: Rows;
  passesPrinting: Uint8Array;
  copiesOf: Float64Array;
  copiesOfPrinting: Float64Array;
  prices: CardPrices | undefined;
}

function passing(library: Library, filter: Filter, view: View, text: ReturnType<typeof searchText>): Passing {
  const { cards, printings, stacks } = library;
  const cardCount = cards.id.length;
  const printingCount = printings.card.length;
  const byCard = view === "cards";
  const testCard = cardTest(library, filter);
  const testPrinting = printingTest(library, filter, !byCard);
  const testStack = stackTest(library, filter);
  const testPrice = priceTest(library, filter);

  // Copies that pass, per printing. One copy has to pass all copy filters by itself.
  const passesStack = new Uint8Array(stacks.printing.length);
  const copiesOfPrinting = new Float64Array(printingCount);
  const ownedPrinting = new Uint8Array(printingCount); // whatever the copy filters say
  stacks.printing.forEach((printing, stack) => {
    const quantity = stacks.quantity[stack]!;
    if (quantity <= 0) return;
    ownedPrinting[printing] = 1;
    if ((testStack && !testStack(stack)) || (text?.stacks && !text.stacks[stack])) return;
    passesStack[stack] = 1;
    copiesOfPrinting[printing]! += quantity;
  });

  // Printings that pass; a card passes if one of its printings does.
  const passesPrinting = new Uint8Array(printingCount);
  const copiesOfCard = new Float64Array(cardCount);
  const ownedCard = new Uint8Array(cardCount);
  const passesCard = new Uint8Array(cardCount);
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
  }
  // A card without any printing in the catalog still is a card, unless a printing or a copy is asked for.
  const asksForPrinting = filter.sets.length > 0 || filter.rarities.length > 0 || testStack !== undefined;
  if (byCard && !asksForPrinting) {
    for (let card = 0; card < cardCount; card++) if (cardOk[card] && (!text || text.wholeCard[card])) passesCard[card] = 1;
  }

  const prices = byCard ? cardPrices(library, passesPrinting, copiesOfPrinting, copiesOfCard) : undefined;
  const rows = byCard ? cardRows(cardCount) : view === "printings" ? printingRows(library) : stackRows(library);
  const copiesOf = byCard ? copiesOfCard : view === "printings" ? copiesOfPrinting : stacks.quantity;
  const { printingOfRow } = rows;
  const kept: number[] = [];
  for (let row = 0; row < rows.count; row++) {
    if (byCard ? !passesCard[row] : !passesPrinting[printingOfRow(row)]) continue;
    const owned = byCard ? ownedCard[row] : ownedPrinting[printingOfRow(row)];
    if (rows.stackOfRow(row) >= 0 ? !passesStack[row] : view === "stacks" && owned) continue;
    if (filter.owned === "owned" && !owned) continue;
    if (filter.owned === "missing" && owned) continue;
    if (!isOpen(filter.copies) && !passes(copiesOf[row] ?? 0, filter.copies)) continue;
    if (prices && testPrice && !testPrice(prices.printing[row]!)) continue;
    kept.push(row);
  }
  return { kept, rows, passesPrinting, copiesOf, copiesOfPrinting, prices };
}

/** The price a row shows; undefined while prices are loading. */
export function rowPrice(library: Library, { printing, from }: Result, row: number): PriceValue | undefined {
  const price = printingPrice(library, printing[row]!);
  return price && from[row] ? { ...price, from: true } : price;
}

interface CardPrices {
  /** Whose price stands for the card; -1 if there is none. */
  printing: Int32Array;
  /** 1 if there are several prices. */
  differ: Uint8Array;
}

function cardPrices({ cards, printings }: Library, passesPrinting: Uint8Array, copiesOfPrinting: Float64Array, copiesOfCard: Float64Array): CardPrices {
  const best = new Int32Array(cards.id.length).fill(-1);
  const differ = new Uint8Array(cards.id.length);
  printings.card.forEach((card, printing) => {
    if (!passesPrinting[printing] || (copiesOfCard[card]! > 0 && copiesOfPrinting[printing] === 0)) return;
    const cents = printings.cents[printing]!;
    if (cents < 0) return;
    const now = best[card]!;
    const ofCard = printings.priceState[printing] === "card";
    if (now >= 0 && ofCard !== (printings.priceState[now] === "card")) {
      if (!ofCard) best[card] = printing;
      return;
    }
    if (now >= 0 && cents !== printings.cents[now]) differ[card] = 1;
    if (now < 0 || cents < printings.cents[now]!) best[card] = printing;
  });
  return { printing: best, differ };
}

/** Numbers everything that can be a row of a view. */
interface Rows {
  count: number;
  cardOfRow: (row: number) => number;
  /** -1 for a card. */
  printingOfRow: (row: number) => number;
  stackOfRow: (row: number) => number;
}

const cardRows = (count: number): Rows => ({ count, cardOfRow: (row) => row, printingOfRow: () => -1, stackOfRow: () => -1 });

const printingRows = ({ printings }: Library): Rows => ({
  count: printings.card.length,
  cardOfRow: (row) => printings.card[row]!,
  printingOfRow: (row) => row,
  stackOfRow: () => -1,
});

/** First the stacks, then every printing, for those without copies. */
function stackRows({ printings, stacks }: Library): Rows {
  const count = stacks.printing.length;
  const printingOfRow = (row: number) => (row < count ? stacks.printing[row]! : row - count);
  return {
    count: count + printings.card.length,
    cardOfRow: (row) => printings.card[printingOfRow(row)]!,
    printingOfRow,
    stackOfRow: (row) => (row < count ? row : -1),
  };
}

function totalsOf({ printings }: Library, copiesOfPrinting: Float64Array, listed: Uint8Array): Pick<Totals, "copies" | "value"> {
  let copies = 0;
  const sum = new ValueSum();
  listed.forEach((isListed, printing) => {
    if (!isListed) return;
    const own = copiesOfPrinting[printing]!;
    copies += own;
    sum.add(printings.cents[printing]!, printings.priceState[printing]!, own);
  });
  return { copies, value: sum.value };
}

interface Columns {
  rows: Rows;
  passesPrinting: Uint8Array;
  copiesOf: Float64Array;
  /** Only in the view of cards. */
  prices: CardPrices | undefined;
  score: Float32Array | undefined;
  lastChanges: LastChanges | undefined;
}

/** Rows without a value come last in both directions; equal ones by name, then in the order of the catalog. */
function comparison(library: Library, { key, descending }: Sort, columns: Columns): (a: number, b: number) => number {
  const { cards } = library;
  const { cardOfRow } = columns.rows;
  const byName = (a: number, b: number) => cards.nameRank[cardOfRow(a)]! - cards.nameRank[cardOfRow(b)]! || a - b;
  const direction = descending ? -1 : 1;
  if (key === "name") return (a, b) => direction * (cards.nameRank[cardOfRow(a)]! - cards.nameRank[cardOfRow(b)]!) || a - b;
  const { score } = columns;
  if (key === "relevance" && score) return (a, b) => direction * (score[cardOfRow(a)]! - score[cardOfRow(b)]!) || byName(a, b); // while somebody types
  const value = sortValues(library, key, columns);
  return (a, b) => {
    const left = value(a);
    const right = value(b);
    if (left === null || right === null) return left === right ? byName(a, b) : left === null ? 1 : -1;
    if (left === right) return byName(a, b);
    return left < right ? -direction : direction;
  };
}

type SortValue = number | string | null;

function sortValues(library: Library, key: Exclude<SortKey, "name">, columns: Columns): (row: number) => SortValue {
  const { cards, printings, sets, stacks } = library;
  const { passesPrinting, copiesOf, prices, score } = columns;
  const { cardOfRow, printingOfRow, stackOfRow } = columns.rows;
  const ofCard = (column: (number | null)[]) => (row: number) => column[cardOfRow(row)]!;

  /** The value of a printing; for a card the best of those that pass. */
  function best(value: (printing: number) => SortValue, better: (a: string | number, b: string | number) => boolean): (row: number) => SortValue {
    if (!prices) return (row) => value(printingOfRow(row));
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
      return (row) => score?.[cardOfRow(row)] ?? null;
    case "copies":
      return (row) => copiesOf[row] ?? 0;
    case "attack":
      return ofCard(cards.attack);
    case "defense":
      return ofCard(cards.defense);
    case "level":
      return ofCard(cards.level);
    case "price":
      return (row) => euros(printings.cents[prices ? prices.printing[row]! : printingOfRow(row)] ?? -1);
    case "printings": {
      const count = cards.id.map(() => 0);
      for (const card of printings.card) count[card]! += 1;
      return ofCard(count);
    }
    case "newest":
      return best((printing) => {
        const set = sets[printings.set[printing]!]!;
        return set.released ?? set.codeReleased;
      }, (a, b) => a > b);
    case "rarity":
      return best((printing) => printings.rarity[printing]!, (a, b) => a < b);
    case "set_code":
      return best((printing) => printings.code[printing]!, (a, b) => a < b);
    case "changed": {
      // A printing has the time of its copies; one without a time of its own has that of its card, as a card has.
      const times = columns.lastChanges;
      const ofPrinting = new Map<number, number>();
      const ofStack = (stack: number) => times?.printings[library.collection?.entries.variant_id[stack] ?? ""];
      if (!prices) stacks.printing.forEach((printing, stack) => ofPrinting.set(printing, Math.max(ofPrinting.get(printing) ?? 0, ofStack(stack) ?? 0)));
      return (row) => {
        const stack = stackOfRow(row);
        const own = prices ? undefined : stack >= 0 ? ofStack(stack) : ofPrinting.get(printingOfRow(row));
        return own || (times?.cards[cards.id[cardOfRow(row)]!] ?? null);
      };
    }
    case "added": {
      const latest = new Map<number, string>();
      stacks.printing.forEach((printing, stack) => {
        const added = stacks.added[stack];
        if (added && added > (latest.get(printing) ?? "")) latest.set(printing, added);
      });
      const ofPrinting = best((printing) => latest.get(printing) ?? null, (a, b) => a > b);
      return (row) => (stackOfRow(row) >= 0 ? stacks.added[row]! : ofPrinting(row));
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
