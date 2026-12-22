import type { Library } from "../library";
import { groupOf } from "../library";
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
}

const CODE = /^[A-Z0-9]{2,6}-[A-Z0-9]*$/;

/**
 * Finds cards by name, archetype and passcode, and printings by set code and by the full name of a rarity.
 * Undefined for an empty text. Storages are not searched; they have a filter.
 */
export function searchText(library: Library, text: string, server?: ServerHits): TextMatch | undefined {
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

  const rarity = rarities.findIndex(({ label, short, known }) => known && (fold(label) === query || (short.length > 2 && fold(short) === query)));
  if (rarity >= 0) {
    printings.rarity.forEach((own, printing) => {
      if (own === rarity) foundPrinting(printing, 680);
    });
  }

  server?.forEach((points, passcode) => {
    const card = cardOf.get(passcode);
    if (card !== undefined && score[card] === 0) foundCard(card, Math.min(points, 1000) * 0.67); // below every own hit, in the server's order
  });

  if (found) {
    for (let card = 0; card < count; card++) {
      if (wholeCard[card]) for (const printing of groupOf(printingsOfCard, card)) found[printing] = 1;
    }
  }
  return { score, printings: found, wholeCard };
}
