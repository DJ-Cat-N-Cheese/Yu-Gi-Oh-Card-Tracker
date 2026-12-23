import { rateText } from "../../data/currency";
import type { Schemas, EntryDetail, EntryInput } from "./data";
import { amount, centsOf, copies, costsOf, dayWords, lineWords, platformName, textOf } from "./words";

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
  /** Of a new sale: the question that `sources` and `takes` answer, see `useSale`. */
  asked?: string;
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

type Given = string | number | null | undefined;
type Both = Pick<EntryInput, "currency"> & { date: string | null; platform?: string; counterparty?: string; reference?: string | null; note?: string; received_on?: string | null; fx_rate?: Given; stated_total?: Given; moments?: EntryInput["moments"]; extras?: EntryInput["extras"]; lines: readonly { item?: Item | null; label?: string; quantity: number; amount?: Given }[] };

const day = (value: string | null | undefined): string => (value ? dayWords(value) : "");

function says(one: Both): Record<string, string> {
  const money = (value: Given) => (value === null || value === undefined ? "" : amount(`${value}`, one.currency));
  const costs = costsOf((one.extras ?? []).map(({ kind, amount: of, note = "" }) => ({ kind, amount: `${of}`, note })));
  const ordered = one.moments?.ordered?.slice(0, 10);
  const cost = (value: number) => (value === 0 ? "" : money(textOf(value)));
  return {
    Date: day(one.date), Ordered: ordered === one.date ? "" : day(ordered), "Paid on": day(one.moments?.paid?.slice(0, 10)), Sent: day(one.moments?.sent?.slice(0, 10)), Received: day(one.received_on),
    "Tracking code": one.moments?.tracking ?? "", Where: platformName((one.platform ?? "").toLowerCase()), "Seller or buyer": one.counterparty ?? "", "Order number": one.reference ?? "",
    Items: one.lines.map((line) => `${copies(line.quantity)}, ${lineWords({ item: line.item ?? null, label: line.label ?? "" }).name}, ${money(line.amount) || "price not known"}`).join("; "),
    Postage: cost(costs.postage), Fees: cost(costs.fees), "Other costs": cost(costs.other), Discount: cost(costs.discount), "Postage from the buyer": cost(costs.received),
    Currency: one.currency ?? "EUR", "Exchange rate": rateText(one.fx_rate === undefined || one.fx_rate === null ? null : `${one.fx_rate}`), Total: money(one.stated_total), Notes: one.note ?? "",
  };
}

/** What the entry says now beside what somebody was about to save, only where the two differ. */
export function differences(now: EntryDetail, mine: EntryInput): { label: string; now: string; mine: string }[] {
  // A total that nobody touched is not sent, and then it stays. So do the days of the way.
  // The rate of the day is found by the server, so there is nothing to compare unless somebody typed one.
  const [there, here] = [says({ ...now, lines: now.line_list }), says({ ...mine, moments: mine.moments ?? now.moments, fx_rate: mine.fx_rate ?? now.fx_rate, stated_total: mine.stated_total === undefined ? now.stated_total : mine.stated_total })];
  return Object.keys(there).filter((label) => there[label] !== here[label]).map((label) => ({ label, now: there[label]!, mine: here[label]! }));
}

type Moments = NonNullable<EntryDetail["moments"]>;
/** As `_step_of` on the server: the day of an import is the one of the payment, if the document names it. */
export const standsForPaid = ({ paid, ordered }: Pick<Moments, "paid" | "ordered">, date: string | null | undefined): boolean => Boolean(date && paid?.slice(0, 10) === date && ordered?.slice(0, 10) !== date);

const at = (moment: string | null, on: string | null) => (moment?.slice(0, 10) === on ? moment : on);

/** When it was ordered, paid, sent and arrived, only if somebody changed one that is not a day of the entry itself. The time a document names stays with its day. */
export function momentsOf(before: Moments, date: string | null, { own: mine, beside, sent, received, tracking }: { own: string; beside: string | null; sent: string | null; received: string | null; tracking: string }): Pick<EntryInput, "moments"> {
  const isPaid = standsForPaid(before, date);
  const other = isPaid ? "ordered" : "paid";
  if (at(before[other], beside) === before[other] && at(before.sent, sent) === before.sent && tracking === (before.tracking ?? "")) return {};
  const own = isPaid ? "paid" : "ordered";
  return { moments: {
    // The day of an import can be the one of the payment, so nobody knows when it was ordered, until another day is the one of the payment.
    [own]: mine !== date ? mine : (before[own] ?? (beside !== null && beside !== mine ? mine : null)), [other]: at(before[other], beside), sent: at(before.sent, sent), arrived: at(before.arrived, received), tracking: tracking || null,
  } };
}
