/** When the guest may come. Kept in this browser; without a place to keep it, it stays away. */
export interface Diary {
  /** The first day in this browser. */
  since: string;
  /** The last day on which it was decided whether it comes. */
  decided?: string;
  /** The highest number of copies that was celebrated or passed before, by collection. */
  marks: Record<string, number>;
}
const KEY = "openyugi-guest";
export const MARKS = [100, 500, 1000, 5000];
export const highestMark = (copies: number): number => MARKS.findLast((mark) => copies >= mark) ?? 0;

/** The name of a collection stays out of the diary, because the diary stays when somebody signs out. */
export const shortKey = (name: string): string => [...name].reduce((sum, letter) => (Math.imul(sum, 31) + letter.codePointAt(0)!) >>> 0, 7).toString(36);

export function readDiary(): Diary | undefined {
  try {
    const { since, decided, marks } = JSON.parse(localStorage.getItem(KEY) ?? "null") as Partial<Diary>;
    return typeof since === "string" ? { since, ...(typeof decided === "string" && { decided }), marks: typeof marks === "object" && marks !== null ? marks : {} } : undefined;
  } catch {
    return undefined;
  }
}
export function keepDiary(diary: Diary): boolean {
  try {
    localStorage.setItem(KEY, JSON.stringify(diary));
    return true;
  } catch {
    return false;
  }
}

/** Somebody called it: it does not come by itself on the same day any more. */
export const called = (diary: Diary | undefined, day: string): Diary => ({ ...(diary ?? { since: day, marks: {} }), decided: day });

/** A quiet moment on Home: what happens, and what is remembered of it. `chance` is from 0 to 1. */
export function decide(diary: Diary | undefined, day: string, chance: number, collection: string | undefined, copies: number): { diary: Diary; does: "walk" | "run" | "nothing" } {
  const mark = highestMark(copies);
  const now: Diary = diary ?? { since: day, marks: {} };
  const known = collection === undefined ? mark : now.marks[collection];
  // A collection that was not seen before is not celebrated for what it has already.
  const marks = collection !== undefined && known === undefined ? { ...now.marks, [collection]: mark } : now.marks;
  const free = now.since !== day && now.decided !== day;
  if (!free) return { diary: { ...now, marks }, does: "nothing" };
  if (collection !== undefined && known !== undefined && mark > known) return { diary: { ...now, decided: day, marks: { ...marks, [collection]: mark } }, does: "run" };
  return { diary: { ...now, decided: day, marks }, does: chance < 0.5 ? "walk" : "nothing" };
}
