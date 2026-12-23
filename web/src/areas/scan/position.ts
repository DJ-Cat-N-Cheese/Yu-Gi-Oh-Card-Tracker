import { readSection, readSlot, sectionPosition, slotName } from "../../data/positions";

const MOST_PAGES = 10_000;
const MOST_SLOTS = 100;

/** What the fields say, as text. */
export interface Typed {
  page: string;
  slot: string;
  section: string;
}

export const typedOf = (position: string | null): Typed => {
  const slot = readSlot(position);
  return { page: slot ? `${slot.page}` : "", slot: slot ? `${slot.slot}` : "", section: readSection(position) ?? "" };
};

/** Page and slot for a binder; the name of a section only where one is there already; nothing for everything else. */
export function askedFor(position: string | null, type: string | undefined): "slot" | "section" | undefined {
  if (readSection(position) !== undefined) return "section";
  return type === "Binder" || position ? "slot" : undefined;
}

const problemOf = (what: string, text: string, other: string, most: number): string | undefined => {
  if (text.trim() === "") return other.trim() === "" ? undefined : `Enter the ${what} too`;
  return /^\d+$/.test(text.trim()) && Number(text) >= 1 && Number(text) <= most ? undefined : `Enter 1 to ${most.toLocaleString("en-US")}`;
};
export const pageProblem = ({ page, slot }: Typed) => problemOf("page", page, slot, MOST_PAGES);
export const slotProblem = ({ page, slot }: Typed) => problemOf("slot", slot, page, MOST_SLOTS);

/** The position to store. What nobody changed stays letter by letter as it was. */
export function positionOf(typed: Typed, start: string | null, asked: "slot" | "section" | undefined): string | null {
  const before = typedOf(start);
  if (asked === undefined) return start;
  if (asked === "section") return typed.section === before.section ? start : typed.section.trim() ? sectionPosition(typed.section.trim()) : null;
  if (typed.page === before.page && typed.slot === before.slot) return start;
  return typed.page.trim() && typed.slot.trim() ? slotName({ page: Number(typed.page), slot: Number(typed.slot) }) : null;
}
