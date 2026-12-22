import { copiesOf, groupOf, type Library } from "../library";

/**
 * Copies per card in a list of passcodes. Alternate artworks have their own passcode but are the same card, so
 * limits, points and missing copies all have to be counted this way. The key is the card's own passcode.
 */
export function countCards(library: Library, passcodes: Iterable<number>): Map<number, number> {
  const counts = new Map<number, number>();
  for (const passcode of passcodes) {
    const card = library.cardOf.get(passcode);
    const id = card === undefined ? passcode : library.cards.id[card]!;
    counts.set(id, (counts.get(id) ?? 0) + 1);
  }
  return counts;
}

/** Copies of a card in the collection: every printing, every artwork. */
export function ownedCopies(library: Library, passcode: number): number {
  const card = library.cardOf.get(passcode);
  if (card === undefined) return 0;
  let copies = 0;
  for (const printing of groupOf(library.printingsOfCard, card)) copies += copiesOf(library, printing);
  return copies;
}

/** What the collection lacks for a deck, by the card's own passcode. */
export function missingCards(library: Library, passcodes: Iterable<number>): Map<number, number> {
  const missing = new Map<number, number>();
  for (const [id, needed] of countCards(library, passcodes)) {
    const lacking = needed - ownedCopies(library, id);
    if (lacking > 0) missing.set(id, lacking);
  }
  return missing;
}

/** Points of a deck under a points list such as Genesys, whichever artwork deck and list name. */
export function deckPoints(library: Library, passcodes: Iterable<number>, points: ReadonlyMap<number, number>): number {
  const byCard = new Map<number, number>();
  for (const [passcode, value] of points) for (const id of countCards(library, [passcode]).keys()) byCard.set(id, value);
  let total = 0;
  for (const [id, copies] of countCards(library, passcodes)) total += copies * (byCard.get(id) ?? 0);
  return total;
}
