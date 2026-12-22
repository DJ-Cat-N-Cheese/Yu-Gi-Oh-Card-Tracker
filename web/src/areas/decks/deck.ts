import type { Library } from "../../data/library";

export const SECTIONS = ["main", "extra", "side"] as const;
export type Section = (typeof SECTIONS)[number];
/** Passcodes, one per copy, in the order of the file. */
export type Cards = Readonly<Record<Section, readonly number[]>>;

export const LIMITS: Readonly<Record<Section, number>> = { main: 60, extra: 15, side: 15 };
/** The server refuses more. */
const MOST_CARDS = 200;

export interface CardFacts {
  /** The card's own passcode, also for an alternate artwork. */
  id: number;
  name: string;
  kind: string;
  level: number | null;
  /** Belongs in the Extra Deck. Undefined: a card of the collection that the catalog has no type for. */
  extra: boolean | undefined;
}
export type Look = (passcode: number) => CardFacts | undefined;

const EXTRA_TYPES = /Fusion|Synchro|XYZ|Link/;

export function lookIn({ cards, cardOf }: Library): Look {
  return (passcode) => {
    const card = cardOf.get(passcode);
    return card === undefined
      ? undefined
      : {
          id: cards.id[card]!,
          name: cards.name[card]!,
          kind: cards.kind[card]!,
          level: cards.level[card]!,
          extra: cards.type[card] ? EXTRA_TYPES.test(cards.type[card]) : undefined,
        };
  };
}

const idOf = (passcode: number, look: Look): number => look(passcode)?.id ?? passcode;

/** Copies in the whole deck; alternate artworks are the same card. */
export function copies(deck: Cards, passcode: number, look: Look): number {
  const id = idOf(passcode, look);
  return SECTIONS.reduce((sum, section) => sum + deck[section].filter((other) => idOf(other, look) === id).length, 0);
}

/**
 * Something the player should know. Nothing is refused because of it, as deck building goes through such states.
 * `moved`: the card was put where it belongs, not where it was dropped.
 */
export type Note = { code: "moved"; to: Section } | { code: "copies"; now: number; allowed: number } | { code: "full"; section: Section; now: number };

/** Where a card goes: the Side Deck takes every card, otherwise its type decides. */
export function sectionFor(passcode: number, wanted: Section, look: Look): Section {
  const card = look(passcode);
  if (wanted === "side" || card?.extra === undefined) return wanted;
  return card.extra ? "extra" : "main";
}

export interface Changed {
  deck: Cards;
  notes: Note[];
}

/** Puts one copy in. `at`: the position in the section, at the end without one. Undefined: the section holds no more. */
export function add(deck: Cards, passcode: number, wanted: Section, look: Look, allowed = 3, at?: number): Changed | undefined {
  const section = sectionFor(passcode, wanted, look);
  if (deck[section].length >= MOST_CARDS) return undefined;
  const cards = deck[section].toSpliced(section === wanted ? (at ?? Infinity) : Infinity, 0, passcode);
  const changed = { ...deck, [section]: cards };
  const notes: Note[] = [];
  if (section !== wanted) notes.push({ code: "moved", to: section });
  const now = copies(changed, passcode, look);
  if (now > allowed) notes.push({ code: "copies", now, allowed });
  if (cards.length > LIMITS[section]) notes.push({ code: "full", section, now: cards.length });
  return { deck: changed, notes };
}

/** Takes one copy out: this artwork first, or else another one of the same card. The same deck if there is none. */
export function takeOut(deck: Cards, passcode: number, section: Section, look: Look): Cards {
  let at = deck[section].lastIndexOf(passcode);
  if (at < 0) at = deck[section].findLastIndex((other) => idOf(other, look) === idOf(passcode, look));
  return at < 0 ? deck : { ...deck, [section]: deck[section].toSpliced(at, 1) };
}

/**
 * Moves the copy at place `index` of a section to another section, or to another place in the same one. `before`: the
 * place it goes in front of, as counted before the move; at the end without one. Undefined: there is no such copy.
 */
export function move(deck: Cards, from: Section, index: number, to: Section, look: Look, before?: number): Changed | undefined {
  const passcode = deck[from][index];
  if (passcode === undefined) return undefined;
  const target = sectionFor(passcode, to, look);
  if (target === from && to !== from) return { deck, notes: [{ code: "moved", to: target }] };
  const without = { ...deck, [from]: deck[from].toSpliced(index, 1) };
  const at = before !== undefined && to === from && index < before ? before - 1 : before;
  // The copies stay the same, so only the size of the new section can be worth a note.
  return add(without, passcode, to, look, Infinity, at);
}

/** Puts all copies of a stack before another one of the same section, or at its end. */
export function reorder(deck: Cards, passcode: number, section: Section, before?: number): Cards {
  if (passcode === before) return deck;
  const lifted = deck[section].filter((other) => other === passcode);
  const rest = deck[section].filter((other) => other !== passcode);
  const at = before === undefined ? -1 : rest.indexOf(before);
  return { ...deck, [section]: rest.toSpliced(at < 0 ? rest.length : at, 0, ...lifted) };
}

/** Sets how many copies of a stack lie in a section. */
export function setCopies(deck: Cards, passcode: number, section: Section, to: number, look: Look, allowed = 3): Changed {
  const same = deck[section].filter((other) => other === passcode).length;
  let changed: Changed = { deck, notes: [] };
  for (let now = same; now > to; now--) changed = { deck: takeOut(changed.deck, passcode, section, look), notes: [] };
  for (let now = same; now < to; now++) changed = add(changed.deck, passcode, section, look, allowed, changed.deck[section].lastIndexOf(passcode) + 1 || undefined) ?? changed;
  return changed;
}

const KINDS = ["monster", "spell", "trap"];

function group(card: CardFacts | undefined): number {
  if (!card) return KINDS.length + 1;
  const kind = KINDS.indexOf(card.kind);
  return kind < 0 ? KINDS.length : kind;
}

/** Monsters by level, highest first, then spells, then traps, each by name; unknown cards last, as they were. */
export function sorted(deck: Cards, section: Section, look: Look): Cards {
  const cards = deck[section].toSorted((a, b) => {
    const [one, two] = [look(a), look(b)];
    return (
      group(one) - group(two) ||
      (one && two ? (two.level ?? 0) - (one.level ?? 0) || one.name.localeCompare(two.name, "en") || a - b : 0)
    );
  });
  return { ...deck, [section]: cards };
}

export interface Stack {
  passcode: number;
  id: number;
  count: number;
}

/** Equal pictures lie on one stack, at the place of the first. Two artworks of a card stay two stacks. */
export function stacks(cards: readonly number[], look: Look): Stack[] {
  const found = new Map<number, Stack>();
  for (const passcode of cards) {
    const stack = found.get(passcode);
    if (stack) stack.count++;
    else found.set(passcode, { passcode, id: idOf(passcode, look), count: 1 });
  }
  return [...found.values()];
}

/**
 * How many copies of each stack are missing. Owned copies are used up from the first section to the last, so
 * three copies in the Main Deck and one in the Side Deck with three owned lack the one in the Side Deck.
 */
export function missingPerStack(deck: Cards, ownedOf: (id: number) => number, look: Look): Record<Section, number[]> {
  const left = new Map<number, number>();
  const missing: Record<Section, number[]> = { main: [], extra: [], side: [] };
  for (const section of SECTIONS) {
    for (const { id, count } of stacks(deck[section], look)) {
      const have = left.get(id) ?? ownedOf(id);
      missing[section].push(Math.max(0, count - have));
      left.set(id, Math.max(0, have - count));
    }
  }
  return missing;
}

export const sameCards = (a: Cards, b: Cards): boolean =>
  SECTIONS.every((section) => a[section].length === b[section].length && a[section].every((card, at) => card === b[section][at]));

const counted = (cards: readonly number[]) => {
  const counts = new Map<number, number>();
  for (const card of cards) counts.set(card, (counts.get(card) ?? 0) + 1);
  return counts;
};
/** What `to` has more of than `from`, one per copy, in the order of `to`. */
function more(to: readonly number[], from: readonly number[]): { card: number; at: number }[] {
  const left = counted(from);
  return to.flatMap((card, at) => {
    const rest = left.get(card) ?? 0;
    left.set(card, rest - 1);
    return rest > 0 ? [] : [{ card, at }];
  });
}

/** Where the card `order[at]` belongs in `cards`: behind its other copies, else behind the nearest card before it. `_place` of the server does the same. */
function placeOf(cards: readonly number[], order: readonly number[], at: number): number {
  const isThere = (card: number) => cards.includes(card);
  const near = [order[at]!, ...order.slice(0, at).toReversed()].find(isThere);
  if (near !== undefined) return cards.lastIndexOf(near) + 1;
  return order.slice(at + 1).some(isThere) ? 0 : cards.length;
}

/**
 * Makes the step from `from` to `to` in another state of the deck: somebody else changed it meanwhile. Undefined: the
 * step does not fit there, as a card is not there to be taken, would be there too often, or only the order changed.
 * `back`: it is an Undo, so cards come back to where they were. Else what was put at the end goes to the end.
 */
export function carry(deck: Cards, from: Cards, to: Cards, back = false): Cards | undefined {
  if (sameCards(deck, from)) return to;
  const next: Record<Section, readonly number[]> = { ...deck };
  let changed = false;
  for (const section of SECTIONS) {
    const cards = [...deck[section]];
    const gone = more(from[section], to[section]);
    const come = more(to[section], from[section]);
    for (const { card } of gone) {
      const at = cards.lastIndexOf(card);
      if (at < 0) return undefined;
      cards.splice(at, 1);
    }
    for (const { card, at } of come) {
      const isLast = !back && !cards.includes(card) && at >= to[section].length - come.length;
      cards.splice(isLast ? cards.length : placeOf(cards, to[section], at), 0, card);
    }
    changed ||= gone.length > 0 || come.length > 0;
    next[section] = cards;
  }
  if (!changed) return undefined;
  const all = (cards: Cards) => counted(SECTIONS.flatMap((section) => cards[section]));
  const before = all(deck);
  return [...all(next)].some(([card, number]) => number > Math.max(3, before.get(card) ?? 0)) ? undefined : next;
}

/**
 * What a step did, in words: `2 Hollow Dragon added`, `Trade-In moved to the Side Deck`.
 */
export function stepWords(from: Cards, to: Cards, nameOf: (passcode: number) => string, sectionName: Readonly<Record<Section, string>>): string {
  const passcodes = [...new Set(SECTIONS.flatMap((section) => [...from[section], ...to[section]]))];
  const copiesOf = (deck: Cards, passcode: number) => SECTIONS.map((section) => deck[section].filter((card) => card === passcode).length);
  const several = (number: number, passcode: number) => (number > 1 ? `${number} ${nameOf(passcode)}` : nameOf(passcode));
  const words = passcodes.flatMap((passcode) => {
    const [old, now] = [copiesOf(from, passcode), copiesOf(to, passcode)];
    const change = now.reduce((sum, number, section) => sum + number - old[section]!, 0);
    if (change !== 0) return [`${several(Math.abs(change), passcode)} ${change > 0 ? "added" : "taken out"}`];
    const at = now.findIndex((number, section) => number > old[section]!);
    return at < 0 ? [] : [`${several(now[at]! - old[at]!, passcode)} moved to the ${sectionName[SECTIONS[at]!]}`];
  });
  if (words.length === 0) return "another order of the cards";
  return words.length > 2 ? `changes to ${words.length} cards` : words.join(", ");
}

export function toYdk(deck: Cards): string {
  return ["#created by OpenYuGi", "#main", ...deck.main, "#extra", ...deck.extra, "!side", ...deck.side, ""].join("\n");
}
