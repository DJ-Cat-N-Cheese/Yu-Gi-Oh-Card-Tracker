import type { Library } from "../../data/library";
import { readSection, readSlot, slotName } from "../../data/positions";
import type { Storage } from "../../data/storages";
import { fold } from "../../data/text";

/** What a new binder starts with, and what older ones without numbers have. */
export const BINDER = { pages: 20, rows: 3, cols: 3 };

export interface Binder {
  pages: number;
  rows: number;
  cols: number;
}

const several = (number: number, word: string): string => `${number.toLocaleString("en-US")} ${word}${number === 1 ? "" : "s"}`;

/** Undefined for a storage without pages. */
export function binderOf(storage: Storage | undefined): Binder | undefined {
  if (storage?.layout_type !== "binder") return undefined;
  return { pages: storage.pages ?? BINDER.pages, rows: storage.rows ?? BINDER.rows, cols: storage.cols ?? BINDER.cols };
}

/** `Binder, 10 pages of 9`, `Box, 3 sections` */
export function describe(storage: Storage | undefined, type = ""): string {
  const kind = storage?.type || type;
  const binder = binderOf(storage);
  if (binder) return `${kind}, ${several(binder.pages, "page")} of ${binder.rows * binder.cols}`;
  const sections = storage?.dividers?.length ?? 0;
  return storage?.layout_type === "box" && sections > 0 ? `${kind}, ${several(sections, "section")}` : kind || "Not described yet";
}

/** The sections of a box in their order, then those that only stand at its cards. */
export function sectionsOf(storage: Storage | undefined, library: Library, stacks: readonly number[]): string[] {
  if (binderOf(storage)) return [];
  const own = storage?.dividers ?? [];
  const used = new Set(stacks.map((stack) => readSection(library.stacks.position[stack])).filter((name) => name !== undefined));
  return [...own, ...[...used].filter((name) => !own.includes(name)).toSorted()];
}

/** The stacks of a binder by slot, and those that are in none it has. */
export function slotsOf(binder: Binder, library: Library, stacks: readonly number[]): { slots: Map<string, number[]>; without: number[] } {
  const slots = new Map<string, number[]>();
  const without: number[] = [];
  for (const stack of stacks) {
    const slot = readSlot(library.stacks.position[stack]);
    if (!slot || slot.page < 1 || slot.page > binder.pages || slot.slot < 1 || slot.slot > binder.rows * binder.cols) without.push(stack);
    else slots.set(slotName(slot), [...(slots.get(slotName(slot)) ?? []), stack]);
  }
  return { slots, without };
}

/** The empty slots in the order of the pages, at most `count`, beginning at `from`. */
export function freeSlots(binder: Binder, taken: { has: (slot: string) => boolean }, count: number, from = { page: 1, slot: 1 }): string[] {
  const free: string[] = [];
  const size = binder.rows * binder.cols;
  for (let at = (from.page - 1) * size + from.slot - 1; at < binder.pages * size && free.length < count; at++) {
    const name = slotName({ page: Math.floor(at / size) + 1, slot: (at % size) + 1 });
    if (!taken.has(name)) free.push(name);
  }
  return free;
}

/** Typed `P2-S4`, `P2` or the name of a section: whether a place is meant, and which copies are there. */
export function placeSearch(text: string, sections: readonly string[]): ((position: string | null) => boolean) | undefined {
  const page = /^p(\d+)$/i.exec(text.trim());
  if (page) return (position) => readSlot(position)?.page === Number(page[1]);
  const slot = readSlot(text);
  if (slot) return (position) => readSlot(position)?.page === slot.page && readSlot(position)?.slot === slot.slot;
  const section = sections.find((name) => fold(name) === fold(text));
  return section === undefined ? undefined : (position) => readSection(position) === section;
}
