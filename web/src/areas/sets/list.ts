import type { Library } from "../../data/library";
import { dayOfSet, type SetProgress } from "../../data/query/sets";
import { fold } from "../../data/text";

export const SORTS = { released: "Release date", name: "Name", cards: "Number of cards", code: "Set code", complete: "Most complete" } as const;
export type SortKey = keyof typeof SORTS;
export interface Sort {
  key: SortKey;
  descending: boolean;
}
export const sortBy = (key: SortKey): Sort => ({ key, descending: key !== "name" && key !== "code" });

export function readSort(text: string | null | undefined, counts: boolean): Sort {
  const key = (text ?? "").replace(/^-/, "");
  return Object.hasOwn(SORTS, key) && (counts || key !== "complete") ? { key: key as SortKey, descending: text!.startsWith("-") } : sortBy("released");
}
export const sortText = ({ key, descending }: Sort): string => `${descending ? "-" : ""}${key}`;

export const STATES = { all: "All sets", started: "Started", complete: "Complete", soon: "Coming soon" } as const;
export type State = keyof typeof STATES;

/** What the list of sets shows. */
export interface SetFilter {
  text: string;
  state: State;
  /** Days. With one of them, a set whose day nobody knows is left out. */
  from: string | null;
  to: string | null;
  least: number | null;
  most: number | null;
}

export const isIn = ({ owned, printings }: SetProgress, state: Exclude<State, "all" | "soon">): boolean => (state === "complete" ? printings > 0 && owned === printings : owned > 0 && owned < printings);
export const isSoon = (day: string | null, today: string): boolean => day !== null && day > today;

const compare = (a: string, b: string) => a.localeCompare(b, "en", { numeric: true, sensitivity: "base" });

/** The sets that pass, by position in `library.sets`, in order. A set without a day, cards or progress comes last, whatever the direction. */
export function listSets(library: Library, progress: readonly SetProgress[], filter: SetFilter, { key, descending }: Sort, today: string): number[] {
  const words = fold(filter.text).split(" ").filter(Boolean);
  const { from, to, least, most, state } = filter;
  const passes = (set: number): boolean => {
    const { name, code } = library.sets[set]!;
    const day = dayOfSet(library.sets[set]!);
    const { cards } = progress[set]!;
    const text = fold(`${name} ${code}`);
    if (!words.every((word) => text.includes(word))) return false;
    if (state === "soon" ? !isSoon(day, today) : state !== "all" && !isIn(progress[set]!, state)) return false;
    if ((from !== null || to !== null) && (day === null || (from !== null && day < from) || (to !== null && day > to))) return false;
    return (least === null || cards >= least) && (most === null || cards <= most);
  };
  const value = (set: number): string | number | null => {
    const { owned, printings, cards } = progress[set]!;
    if (key === "released") return dayOfSet(library.sets[set]!);
    if (key === "cards") return cards || null;
    return owned > 0 ? owned / printings : null;
  };
  const direction = descending ? -1 : 1;
  const byName = (a: number, b: number) => compare(library.sets[a]!.name, library.sets[b]!.name) || a - b;
  return library.sets.map((_, set) => set).filter(passes).toSorted((a, b) => {
    if (key === "name") return direction * byName(a, b);
    if (key === "code") return direction * compare(library.sets[a]!.code, library.sets[b]!.code) || byName(a, b);
    const [left, right] = [value(a), value(b)];
    if (left === right) return byName(a, b);
    if (left === null || right === null) return left === null ? 1 : -1;
    return left < right ? -direction : direction;
  });
}

/** The pictures of the rarest cards of a set, the rarest first. */
export type Rarest = (setId: string) => readonly number[];
const IN_FAN = 5;
let lastRarest: { version: string; rarest: Rarest } | undefined;

/** The same function as long as the catalog is the same, so that the tiles need not be drawn again. It looks only when it is asked. */
export function rarestOf(library: Library): Rarest {
  if (lastRarest?.version === library.version) return lastRarest.rarest;
  const { cards, printings, sets } = library;
  let bySet: Map<string, Map<number, { image: number; rarity: number }>> | undefined;
  const read = () => {
    const found = new Map<string, Map<number, { image: number; rarity: number }>>();
    for (let printing = 0; printing < printings.listed; printing++) {
      const card = printings.card[printing]!;
      const image = printings.image[printing] ?? cards.images[card]?.[0];
      if (image === undefined) continue;
      const { id } = sets[printings.set[printing]!]!;
      const ofSet = found.get(id) ?? new Map<number, { image: number; rarity: number }>();
      const rarity = printings.rarity[printing]!;
      if (rarity < (ofSet.get(card)?.rarity ?? Infinity)) ofSet.set(card, { image, rarity });
      found.set(id, ofSet);
    }
    return found;
  };
  const rarest: Rarest = (setId) => {
    bySet ??= read();
    return [...(bySet.get(setId)?.values() ?? [])].toSorted((a, b) => a.rarity - b.rarity).slice(0, IN_FAN).map(({ image }) => image);
  };
  lastRarest = { version: library.version, rarest };
  return rarest;
}
