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
