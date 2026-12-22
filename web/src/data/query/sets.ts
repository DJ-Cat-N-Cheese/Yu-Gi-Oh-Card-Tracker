import { copiesOf, groupOf, type CardSet, type Library } from "../library";

export interface SetProgress {
  /** Entries of the set's list: a code in one rarity, with all its artworks. */
  printings: number;
  owned: number;
  /** Copies from this set only; the same card from another set does not count. */
  copies: number;
  /** Different cards in the list, how many of them are owned from this set, and how many only from other sets. */
  cards: number;
  ownedCards: number;
  elsewhere: number;
}

/** How much of each set is owned, by position in `library.sets`. */
export function setProgress(library: Library): SetProgress[] {
  const progress = library.sets.map(() => ({ printings: 0, owned: 0, copies: 0, cards: 0, ownedCards: 0, elsewhere: 0 }));
  const seen = new Map<string, boolean>();
  library.printings.set.forEach((set, printing) => {
    const own = progress[set]!;
    const key = `${set}|${library.printings.code[printing]}|${library.printings.rarity[printing]}`;
    const copies = copiesOf(library, printing);
    const counted = seen.get(key);
    if (counted === undefined) own.printings++;
    if (copies > 0 && !counted) own.owned++;
    own.copies += copies;
    seen.set(key, Boolean(counted) || copies > 0);
  });
  library.cards.id.forEach((_, card) => {
    const ownFrom = new Map<number, boolean>();
    let any = false;
    for (const printing of groupOf(library.printingsOfCard, card)) {
      const set = library.printings.set[printing]!;
      const has = copiesOf(library, printing) > 0;
      any ||= has;
      ownFrom.set(set, Boolean(ownFrom.get(set)) || has);
    }
    for (const [set, has] of ownFrom) {
      const own = progress[set]!;
      own.cards++;
      if (has) own.ownedCards++;
      else if (any) own.elsewhere++;
    }
  });
  return progress;
}

/** `50`: never 100 before the last one is there, and never 0 after the first one. */
export function percentOwned({ owned, total }: { owned: number; total: number }): number {
  if (owned === 0 || total === 0) return 0;
  return owned >= total ? 100 : Math.min(99, Math.max(1, Math.round((100 * owned) / total)));
}

/** When it comes or came out; null if nobody knows. */
export const dayOfSet = ({ released, codeReleased }: CardSet): string | null => released ?? codeReleased;

/** The newest first; sets without a known day follow, by name, instead of vanishing. */
export function newestSets(library: Library): number[] {
  const { sets } = library;
  const day = (set: number) => sets[set]!.released ?? sets[set]!.codeReleased ?? "";
  return sets
    .map((_, set) => set)
    .toSorted((a, b) => day(b).localeCompare(day(a)) || sets[a]!.name.localeCompare(sets[b]!.name, "en", { numeric: true }));
}
