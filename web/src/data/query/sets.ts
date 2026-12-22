import { copiesOf, type Library } from "../library";

export interface SetProgress {
  /** Entries of the set's list: a code in one rarity, with all its artworks. */
  printings: number;
  owned: number;
  /** Copies from this set only; the same card from another set does not count. */
  copies: number;
}

/** How much of each set is owned, by position in `library.sets`. */
export function setProgress(library: Library): SetProgress[] {
  const progress = library.sets.map(() => ({ printings: 0, owned: 0, copies: 0 }));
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
  return progress;
}

/** The newest first; sets without a known day follow, by name, instead of vanishing. */
export function newestSets(library: Library): number[] {
  const { sets } = library;
  const day = (set: number) => sets[set]!.released ?? sets[set]!.codeReleased ?? "";
  return sets
    .map((_, set) => set)
    .toSorted((a, b) => day(b).localeCompare(day(a)) || sets[a]!.name.localeCompare(sets[b]!.name, "en", { numeric: true }));
}
