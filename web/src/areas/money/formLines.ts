import type { Schemas, EntryDetail, EntryInput } from "./data";
import { centsOf, textOf } from "./words";

export type EntryType = "buy" | "sell" | "expense" | "adjust";
type Item = Schemas["ItemRef"];
export type Stack = Schemas["StackOut"];
type LineInput = Schemas["LineInput"];

/** One item while an entry is written. */
export interface FormLine {
  key: string;
  /** The line of the entry it replaces; null for a new one. */
  id: string | null;
  item: Item | null;
  label: string;
  image: number | null;
  quantity: number;
  /** For all copies together. Null: not known. */
  cents: number | null;
  reason: string | null;
  link: Record<string, string>;
  /** Of a sale: undefined takes the oldest purchases. */
  sources: LineInput["sources"];
  unknown: number | undefined;
  /** Of a new sale: the stacks its cards leave. */
  takes: (Omit<Stack, "quantity"> & { quantity: number })[];
}

let made = 0;
export const newLine = (): FormLine => ({ key: `new-${made++}`, id: null, item: null, label: "", image: null, quantity: 1, cents: null, reason: null, link: {}, sources: undefined, unknown: undefined, takes: [] });

export const linesOf = (entry: EntryDetail): FormLine[] => entry.line_list.map((line) => {
  const known = line.sources.flatMap(({ lot_id: lot, quantity }) => (lot === null ? [] : [{ lot, quantity }]));
  const chosen = entry.type === "sell" || entry.type === "adjust";
  return {
    key: line.id, id: line.id, item: line.item, label: line.label, image: line.image_id, quantity: line.quantity, cents: centsOf(line.amount) ?? null, reason: line.reason, link: line.link,
    sources: chosen && known.length > 0 ? known : undefined, unknown: chosen && line.unknown_quantity > 0 ? line.unknown_quantity : undefined, takes: [],
  };
});

export function inputOf(line: FormLine, type: EntryType, isExpected = false): LineInput {
  return {
    ...(line.id !== null && { id: line.id }),
    item: line.item, label: line.label, quantity: line.quantity, amount: textOf(line.cents), link: line.link, reason: line.reason,
    ...(line.sources && { sources: line.sources }),
    ...(line.unknown !== undefined && { unknown_quantity: line.unknown }),
    ...(type === "buy" && isExpected && line.item && { expected: line.quantity }),
  };
}

/** Which stacks `quantity` copies leave: first the one somebody chose, then the others. Undefined: there are not enough. */
export function takeFrom(stacks: readonly Stack[], chosen: number, quantity: number): Stack[] | undefined {
  const order = [stacks[chosen], ...stacks.filter((_, at) => at !== chosen)].filter((one) => one !== undefined);
  const taken: Stack[] = [];
  let left = quantity;
  for (const stack of order) {
    if (left === 0) break;
    const some = Math.min(left, stack.quantity);
    if (some > 0) taken.push({ ...stack, quantity: some });
    left -= some;
  }
  return left === 0 ? taken : undefined;
}

export type Copy = { kind: "oldest" } | { kind: "unknown" } | { kind: "lot"; lot: string };

/** Where the sold copies come from, for the ledger. More copies than were ever bought are sold with an unknown cost, and that is said. */
export function sourcesFor(copy: Copy, quantity: number, available: number): Pick<FormLine, "sources" | "unknown"> {
  if (copy.kind === "lot") return { sources: [{ lot: copy.lot, quantity }], unknown: undefined };
  const unknown = copy.kind === "unknown" ? quantity : Math.max(0, quantity - available);
  return { sources: undefined, unknown: unknown > 0 ? unknown : undefined };
}

export const totalOf = (lines: readonly FormLine[]): number | null => (lines.some(({ cents }) => cents === null) ? null : lines.reduce((sum, { cents }) => sum + cents!, 0));
export type { EntryInput };
