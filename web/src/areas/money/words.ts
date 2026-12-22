import type { components } from "../../api/schema";
import { dayNumber, money, today } from "../../data/money";

type Schemas = components["schemas"];
type Entry = Schemas["EntryRow"];
type Extra = Schemas["ExtraDetail"];
type Line = Schemas["LineDetail"];

const dayFormat = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
/** `18 Dec 2026` */
export const dayWords = (day: string): string => dayFormat.format(new Date(`${day.slice(0, 10)}T00:00:00Z`));

const PLATFORMS: Record<string, string> = { cardmarket: "Cardmarket", ebay: "eBay", tcgplayer: "TCGplayer", whatnot: "Whatnot" };
/** The ledger keeps the names of platforms in small letters. */
export const platformName = (platform: string): string => PLATFORMS[platform.toLowerCase()] ?? `${platform.charAt(0).toUpperCase()}${platform.slice(1)}`;

export const number = (value: number): string => value.toLocaleString("en-US");
export const some = (count: number, one: string, many = `${one}s`): string => `${number(count)} ${count === 1 ? one : many}`;
export const copies = (count: number): string => some(count, "copy", "copies");
const cardsOrCopies = ({ copies: all, cards }: Pick<Entry, "copies" | "cards">): string => (cards === all ? some(all, "card") : copies(all));

/** An amount of the server, in the main unit as text. Unknown is said, never shown as 0. */
export const amount = (value: string | null | undefined, currency = "EUR"): string => (value === null || value === undefined ? "not known" : money(Number(value), currency));
/** With its sign, for a result. */
export function signed(value: string | null | undefined, currency = "EUR"): string {
  const text = amount(value, currency);
  return Number(value) > 0 ? `+${text}` : text;
}
export const isZero = (value: string | null | undefined): boolean => value !== null && value !== undefined && Number(value) === 0;
/** Green or red, and neither for nothing or unknown. */
export const lookOf = (value: string | null | undefined): string | undefined => (Number(value) > 0 ? "money-good" : Number(value) < 0 ? "money-bad" : undefined);

/** Whole cents, so that adding up has no rounding. */
export const centsOf = (value: string | null | undefined): number | undefined => (value === null || value === undefined ? undefined : Math.round(Number(value) * 100));
export const textOf = (cents: number | null): string | null => (cents === null ? null : `${cents < 0 ? "-" : ""}${Math.trunc(Math.abs(cents) / 100)}.${`${Math.abs(cents) % 100}`.padStart(2, "0")}`);
/** Undefined parts make the sum unknown. */
export const sum = (values: readonly (string | null)[]): string | null => (values.includes(null) ? null : textOf(values.reduce((all, one) => all + centsOf(one)!, 0)));

export const REASONS: Record<string, string> = {
  missing: "Did not arrive", not_sent: "Not sent", cancelled: "Cancelled", lost: "Lost", damaged: "Damaged", given_away: "Given away", refund: "Money back", found: "Found", opening_balance: "Opening amount",
};

const nameOf = ({ item, label }: { item: Schemas["ItemRef"] | null; label: string }): string => (typeof item?.info?.["name"] === "string" && item.info["name"]) || label || item?.label || "";
/** Name and set code of a line. The label of a card holds both. */
export function lineWords(line: Pick<Line, "item" | "label">): { name: string; code: string; rarity: string; language: string | undefined } {
  const info = line.item?.info ?? {};
  const code = typeof info["set_code"] === "string" ? info["set_code"] : "";
  const label = nameOf(line) || "Not named";
  return { name: code && label.endsWith(` ${code}`) ? label.slice(0, -code.length - 1) : label, code, rarity: typeof info["rarity"] === "string" ? info["rarity"] : "", language: line.item?.facets?.["language"] };
}

export function titleOf(entry: Entry): string {
  const { type, first, counterparty } = entry;
  const platform = platformName(entry.platform);
  const label = first ? lineWords(first).name : "";
  if (type === "sell") return `Sold: ${entry.lines === 1 ? `${entry.copies > 1 ? `${number(entry.copies)} × ` : ""}${label}` : cardsOrCopies(entry)}`;
  if (type === "adjust") {
    const why = REASONS[first?.reason ?? ""] ?? "Correction";
    return first?.reason === "opening_balance" ? `${why}, ${copies(entry.copies)}` : `${why}: ${entry.lines === 1 ? label : cardsOrCopies(entry)}`;
  }
  return counterparty || platform || label || (type === "buy" ? "Purchase" : "Expense");
}

/** Second line: what is certain, and then what somebody should look at. */
export function detailOf(entry: Entry): { facts: string; look: string } {
  const { type, first, date, currency, state } = entry;
  const platform = platformName(entry.platform);
  const title = titleOf(entry);
  const named = first && entry.lines === 1 && first.item?.kind !== "card" ? `${entry.copies > 1 ? `${number(entry.copies)} × ` : ""}${lineWords(first).name}` : undefined;
  const facts = [
    date ? dayWords(date) : "No date",
    platform !== title && platform,
    (type === "buy" || type === "expense") && entry.lines > 0 && (named ? named !== title && named : type === "buy" ? cardsOrCopies(entry) : some(entry.lines, "item")),
    type === "sell" && !isZero(entry.costs) && `fees and postage ${amount(entry.costs, currency)}`,
    type === "sell" && (entry.cost === null ? "cost not known" : entry.lines === 1 && `bought for ${amount(entry.cost)}`),
  ];
  const look = [
    state === "undone" ? "import undone" : state === "no_date" && "not counted",
    entry.on_the_way > 0 && `${number(entry.on_the_way)} on the way`,
    entry.not_received > entry.on_the_way && `${number(entry.not_received - entry.on_the_way)} not received`,
    entry.taken_out > 0 && `${number(entry.taken_out)} taken out again`,
    state !== "undone" && entry.total !== null && entry.no_rate && "no exchange rate",
  ];
  return { facts: facts.filter(Boolean).join(", "), look: look.filter(Boolean).join(", ") };
}

/** The amount at the end of a row: money that left has a minus. */
export function figureOf(entry: Entry): { text: string; look: string | undefined; more: string } {
  const { type, total, known, currency, state } = entry;
  if (type === "adjust" && (total === null || isZero(total)) && isZero(known)) return { text: "", look: undefined, more: "" };
  const out = type === "buy" || type === "expense" || entry.first?.reason === "opening_balance";
  if (total === null) return { text: "not known", look: "money-unknown", more: isZero(known) ? "" : `${amount(known, currency)} is known` };
  if (state === "undone") return { text: amount(total, currency), look: "money-unknown", more: "" };
  return out ? { text: money(-Number(total), currency), look: undefined, more: "" } : { text: signed(total, currency), look: "money-good", more: "" };
}

/** How the parts of the costs are shown and entered: as positive amounts, each in its own field. */
export interface Costs {
  postage: number;
  /** What the buyer paid for it. */
  received: number;
  fees: number;
  other: number;
  discount: number;
}
type Kind = Extra["kind"];
const PART: Record<keyof Costs, { kind: Kind; sign: 1 | -1 }> = {
  postage: { kind: "shipping", sign: 1 }, received: { kind: "shipping", sign: -1 }, fees: { kind: "fee", sign: 1 }, other: { kind: "other", sign: 1 }, discount: { kind: "discount", sign: -1 },
};
const partOf = ({ kind, amount: value }: Extra): keyof Costs =>
  kind === "shipping" ? (Number(value) < 0 ? "received" : "postage") : kind === "fee" ? "fees" : kind === "discount" ? "discount" : "other";

export function costsOf(extras: readonly Extra[]): Costs {
  const costs: Costs = { postage: 0, received: 0, fees: 0, other: 0, discount: 0 };
  for (const extra of extras) costs[partOf(extra)] += centsOf(extra.amount)! * PART[partOf(extra)].sign;
  return costs;
}
/** Parts that nobody changed stay as they were entered, with their notes. */
export function extrasOf(costs: Costs, before: readonly Extra[] = []): Extra[] {
  const old = costsOf(before);
  return (Object.keys(PART) as (keyof Costs)[]).flatMap((part) => {
    if (costs[part] === old[part]) return before.filter((extra) => partOf(extra) === part);
    return costs[part] === 0 ? [] : [{ kind: PART[part].kind, amount: textOf(costs[part] * PART[part].sign)!, note: "" }];
  });
}

/** The time a page counts: everything, one year, or two dates. */
export type Period = { from: string | null; to: string | null };
export const ALL_TIME: Period = { from: null, to: null };
export const yearPeriod = (year: number): Period => ({ from: `${year}-01-01`, to: `${year}-12-31` });
export function periodWords({ from, to }: Period): string {
  if (!from && !to) return "All time";
  const year = from?.slice(0, 4);
  if (year && from === `${year}-01-01` && to === `${year}-12-31`) return year;
  if (!from) return `Until ${dayWords(to!)}`;
  return to ? `${dayWords(from)} to ${dayWords(to)}` : `Since ${dayWords(from)}`;
}
const DAY = /^\d{4}-\d\d-\d\d$/;
/** A day from the address; anything else is ignored. */
export const dayIn = (text: string | null): string | null => (text && DAY.test(text) && !Number.isNaN(Date.parse(text)) ? text : null);
export const isPastOrToday = (day: string): boolean => dayNumber(day) <= dayNumber(today());

/** Value of several collections together, day by day. A collection keeps its last value on days it has none. */
export function valueByDay(histories: readonly (readonly { date: string; value: string }[])[]): { day: number; cents: number }[] {
  const changes = histories.flatMap((points, at) => points.map(({ date, value }) => ({ day: dayNumber(date), at, cents: centsOf(value)! }))).toSorted((a, b) => a.day - b.day);
  const now = new Map<number, number>();
  const days = new Map<number, number>();
  for (const { day, at, cents } of changes) {
    now.set(at, cents);
    days.set(day, [...now.values()].reduce((all, one) => all + one, 0));
  }
  return [...days].map(([day, cents]) => ({ day, cents }));
}

/** What was put in, at the end of each month; the running month counts until today. Months nobody can say are left out. */
export function putInByMonth(months: readonly { month: string; net_so_far: string | null }[], now = today()): { day: number; cents: number }[] {
  return months.flatMap(({ month, net_so_far: net }) => {
    if (net === null) return [];
    const [year, of] = month.split("-").map(Number) as [number, number];
    const last = dayNumber(new Date(Date.UTC(year, of, 0)).toISOString());
    return [{ day: Math.min(last, dayNumber(now)), cents: centsOf(net)! }];
  });
}

/** Sealed products belong to no collection. Under a chosen one they are not missing; All collections names them. */
export const heldWithoutCost = ({ unknown }: components["schemas"]["ResultLineOut"]): number => unknown.copies_held - unknown.copies_held_no_collection;
