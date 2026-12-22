/** Where a copy is inside its storage, as text beside the stack: `P3-S5` in a binder, `Div: Hand traps` in a box. */
export interface Slot {
  page: number;
  slot: number;
}

export const slotName = ({ page, slot }: Slot): string => `P${page}-S${slot}`;

export function readSlot(position: string | null | undefined): Slot | undefined {
  const found = /^\s*P(\d+)\s*-\s*S(\d+)\s*$/i.exec(position ?? "");
  return found ? { page: Number(found[1]), slot: Number(found[2]) } : undefined;
}

export const sectionPosition = (section: string): string => `Div: ${section}`;

/** The section of a box. Older files also have the bare name. Undefined for a slot and for no position. */
export function readSection(position: string | null | undefined): string | undefined {
  const text = position?.trim();
  return text && !readSlot(text) ? text.replace(/^Div:\s*/i, "") || undefined : undefined;
}

/** `Page 3, slot 5`, `Hand traps` */
export function positionWords(position: string): string {
  const slot = readSlot(position);
  return slot ? `Page ${slot.page}, slot ${slot.slot}` : (readSection(position) ?? position);
}

const collator = new Intl.Collator("en", { sensitivity: "base", numeric: true });
/** Slots in the order of the pages, then sections, then what has no position. */
export function comparePositions(a: string | null, b: string | null): number {
  const [left, right] = [readSlot(a), readSlot(b)];
  if (left && right) return left.page - right.page || left.slot - right.slot;
  if (left || right) return left ? -1 : 1;
  const [first, second] = [readSection(a), readSection(b)];
  if (first === undefined || second === undefined) return first === second ? 0 : first === undefined ? 1 : -1;
  return collator.compare(first, second);
}
