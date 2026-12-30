import type { Library } from "../library";
import { groupOf } from "../library";
import { readSection, readSlot } from "../positions";
import { withoutRegion } from "../setCodes";
import { fold } from "../text";

/** Hits of the server for the same text: typing errors, other languages, card texts. Score by passcode. */
export type ServerHits = ReadonlyMap<number, number>;

export interface TextMatch {
  /** Per card; 0 means not found. Higher is better, on the scale of the server. */
  score: Float32Array;
  /** Set if some cards were found only by a set code or rarity: then only these printings count. */
  printings: Uint8Array | undefined;
  /** Cards for which every printing counts. */
  wholeCard: Uint8Array;
  /** Set if some copies were found only by where they are kept: then only these copies count. */
  stacks: Uint8Array | undefined;
}

const CODE = /^[A-Z0-9]{2,6}-[A-Z0-9]*$/;

/**
 * Finds cards by name, archetype and passcode, printings by set code and rarity, and with `places` copies by their
 * storage. Undefined for an empty text.
 */
export function searchText(library: Library, text: string, server?: ServerHits, places = false): TextMatch | undefined {
  const trimmed = text.trim();
  if (!trimmed) return undefined;
  const { cards, printings, rarities, sets, printingsOfCard, cardOf } = library;
  const count = cards.id.length;
  const score = new Float32Array(count);
  const wholeCard = new Uint8Array(count);
  let found: Uint8Array | undefined;

  const foundCard = (card: number, points: number) => {
    wholeCard[card] = 1;
    if (points > score[card]!) score[card] = points;
  };
  const foundPrinting = (printing: number, points: number) => {
    found ??= new Uint8Array(printings.card.length);
    found[printing] = 1;
    const card = printings.card[printing]!;
    if (points > score[card]!) score[card] = points;
  };

  const query = fold(trimmed);
  if (query) {
    const words = query.split(" ");
    for (let card = 0; card < count; card++) {
      const name = cards.folded[card]!;
      const at = name.indexOf(query);
      if (at === 0) foundCard(card, name === query ? 960 : 920 - Math.min(20, (name.length - query.length) * 0.4));
      else if (at > 0) foundCard(card, 850 - Math.min(20, (name.length - query.length) * 0.3));
      else if (words.length > 1 && words.every((word) => name.includes(word))) foundCard(card, 820);
      const archetype = cards.foldedArchetype[card]!;
      if (query.length > 2 && archetype.includes(query)) foundCard(card, archetype === query ? 750 : 700);
    }
  }

  if (/^\d{4,10}$/.test(trimmed)) {
    const card = cardOf.get(Number(trimmed));
    if (card !== undefined) foundCard(card, 1000);
  }

  const code = trimmed.toUpperCase();
  const isSet = sets.some((set) => set.code !== "" && set.code === code);
  if (CODE.test(code) || isSet) {
    const stripped = withoutRegion(code, library.vocabulary.regions);
    printings.code.forEach((printingCode, printing) => {
      const own = printingCode.toUpperCase();
      if (own === code) foundPrinting(printing, 980);
      else if (isSet ? sets[printings.set[printing]!]!.code === code : own.startsWith(code)) foundPrinting(printing, 780);
    });
    // A code of another region finds the same printing under the region the catalog lists.
    if (!isSet && !found) {
      printings.code.forEach((printingCode, printing) => {
        if (withoutRegion(printingCode.toUpperCase(), library.vocabulary.regions) === stripped) foundPrinting(printing, 900);
      });
    }
  }

  // A code that was corrected in the card catalog still finds the copies that were saved with it.
  if (CODE.test(code)) {
    library.stacks.formerCode?.forEach((former, stack) => {
      if (former?.toUpperCase().startsWith(code)) foundPrinting(library.stacks.printing[stack]!, former.toUpperCase() === code ? 980 : 780);
    });
  }

  const wanted = raritiesFor(rarities, query);
  if (wanted.size > 0) {
    printings.rarity.forEach((own, printing) => {
      if (wanted.has(own)) foundPrinting(printing, 680);
    });
  }

  server?.forEach((points, passcode) => {
    const card = cardOf.get(passcode);
    if (card !== undefined && score[card] === 0) foundCard(card, Math.min(points, 1000) * 0.67); // below every own hit, in the server's order
  });

  // Last, for only here a part of the copies of a printing can be meant.
  const placed = places && query ? stacksAt(library, query) : undefined;
  let stacks: Uint8Array | undefined;
  if (placed) {
    const { printing } = library.stacks;
    stacks = new Uint8Array(printing.length);
    for (let stack = 0; stack < stacks.length; stack++) if (found?.[printing[stack]!] || wholeCard[printings.card[printing[stack]!]!]) stacks[stack] = 1;
    for (let stack = 0; stack < stacks.length; stack++) {
      if (placed[stack] === 0) continue;
      stacks[stack] = 1;
      foundPrinting(printing[stack]!, placed[stack]!);
    }
  }

  if (found) {
    for (let card = 0; card < count; card++) {
      if (wholeCard[card]) for (const printing of groupOf(printingsOfCard, card)) found[printing] = 1;
    }
  }
  return { score, printings: found, wholeCard, stacks };
}

const PART_FROM = 3;
const INSIDE_FROM = 5;
/** The rarity with this name. Without one, every rarity in which a word begins like it, `sec`, or has a longer part of it, `light`. */
function raritiesFor(rarities: Library["rarities"], query: string): Set<number> {
  const which = (test: (label: string, shorts: string[]) => boolean) =>
    rarities.flatMap(({ label, short, tiny, known }, rarity) => (known && test(fold(label), [fold(short), fold(tiny)]) ? [rarity] : []));
  const exact = which((label, shorts) => label === query || (query.length > 2 && shorts.includes(query)));
  return new Set(exact.length > 0 || query.length < PART_FROM ? exact : which((label) => (query.length >= INSIDE_FROM && !query.includes(" ") ? label.includes(query) : ` ${label}`.includes(` ${query}`))));
}

/** Points for the copies in a storage with this name or a part of it, or in a section or slot, `traps`, `p3`, also both: `blue binder p3`. Undefined if there are none. */
function stacksAt({ stacks, storages }: Library, query: string): Uint16Array | undefined {
  const names = storages.map(({ name }) => fold(name));
  const words = query.split(" ");
  const points = (storage: number, place: string): number => {
    const name = names[storage]!;
    const position = fold(place);
    if (name === query) return 850;
    if (query.length > 2 && name.includes(query)) return 770;
    if (!position) return 0;
    if (position === query) return 860;
    const section = fold(readSection(place) ?? "");
    if (section === query || (query.length > 2 && section.includes(query))) return 765;
    const slot = readSlot(place);
    if (slot && query === `p${slot.page}`) return 765;
    const [inName, others] = [words.filter((word) => name.includes(word)), words.filter((word) => !name.includes(word))];
    return inName.length > 0 && others.length > 0 && others.every((word) => position.split(" ").includes(word)) ? 780 : 0;
  };
  // Thousands of copies share a place, and folding a text takes time.
  const known = storages.map(() => new Map<string, number>());
  const found = new Uint16Array(stacks.storage.length);
  let isAny = false;
  for (let stack = 0; stack < found.length; stack++) {
    const storage = stacks.storage[stack]!;
    if (storage < 0 || stacks.quantity[stack]! <= 0) continue;
    const position = stacks.position[stack] ?? "";
    let own = known[storage]!.get(position);
    if (own === undefined) known[storage]!.set(position, (own = points(storage, position)));
    if (own === 0) continue;
    found[stack] = own;
    isAny = true;
  }
  return isAny ? found : undefined;
}
