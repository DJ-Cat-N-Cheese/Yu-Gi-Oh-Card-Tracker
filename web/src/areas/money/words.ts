import type { components } from "../../api/schema";
import { dayNumber, money, today } from "../../data/money";

type Schemas = components["schemas"];
type Entry = Schemas["EntryRow"];
type Extra = Schemas["ExtraDetail"];
type Line = Schemas["LineDetail"];

const dayFormat = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
/** `18 Dec 2026` */
export const dayWords = (day: string): string => dayFormat.format(new Date(`${day.slice(0, 10)}T00:00:00Z`));

export const daysBetween = (from: string, to: string): number => dayNumber(to) - dayNumber(from);

/** The four steps of an order. `words`: what to say where the day is missing. Not yet is only said while nothing later is known. */
export function stepsOf({ moments, on_the_way: way }: Pick<Schemas["EntryDetail"], "moments" | "on_the_way">): { label: string; at: string | null; words: string }[] {
  const steps = (["ordered", "paid", "sent", "arrived"] as const).map((step) => moments?.[step] ?? null);
  const isFollowed = steps.some((at) => at?.includes("T")); // a document said it; an entry by hand has only days
  return ["Ordered", "Paid", "Sent", "Arrived"].map((label, index) => ({
    label, at: steps[index]!,
    words: way > 0 && steps.slice(index).every((at) => at === null) && (isFollowed || index === 3) ? "not yet" : "unknown",
  }));
}

const PLATFORMS: Record<string, string> = { cardmarket: "Cardmarket", ebay: "eBay", tcgplayer: "TCGplayer", whatnot: "Whatnot" };
/** The ledger keeps the names of platforms in small letters. `card-market` is Cardmarket, as for the server (`_same`). */
export const platformName = (platform: string): string => PLATFORMS[platform.toLowerCase().replace(/[\s_-]+/g, "")] ?? `${platform.charAt(0).toUpperCase()}${platform.slice(1)}`.replace(/[-_]+/g, " ");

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
  const { type, total, paid, original_total: original, known, currency, state } = entry;
  if (type === "adjust" && (total === null || isZero(total)) && isZero(known)) return { text: "", look: undefined, more: "" };
  const out = type === "buy" || type === "expense" || entry.first?.reason === "opening_balance";
  if (total === null) return { text: "not known", look: "money-unknown", more: isZero(known) ? "" : `${amount(known, currency)} is known` };
  if (state === "undone") return { text: amount(total, currency), look: "money-unknown", more: "" };
  // What came back stands in the amount of its order already.
  if (type === "adjust" && ["refund", "not_sent", "missing", "cancelled"].includes(entry.first?.reason ?? "")) return { text: signed(total, currency), look: "money-unknown", more: "in the amount of its order" };
  const [counts, before] = type === "buy" ? [paid ?? total, original ?? total] : [total, total];
  if (out) return { text: money(-Number(counts), currency), look: undefined, more: centsOf(counts) === centsOf(before) ? "" : `${amount(before, currency)} ordered` };
  return { text: signed(total, currency), look: "money-good", more: "" };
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

/** Both ends the right way round, also from an address that somebody typed. */
export const timeIn = (from: string | null, to: string | null): Period => {
  const [first, last] = [dayIn(from), dayIn(to)];
  return first && last && first > last ? { from: last, to: first } : { from: first, to: last };
};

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

type Result = Schemas["ResultLineOut"];
/** `all`: everything so far. `time`: the money of some months. `held`: the cards that lie in one collection now. */
export type Scope = "all" | "time" | "held";
/** One figure. `null`: not known; `undefined`: there is nothing to say. `marks`: what is missing in it, or what else belongs to it. */
export interface Figure { value: string | null | undefined; marks: string[] }

/**
 * What a result (all time) holds besides "now or sold, less paid", with its sign: money back for copies that are gone,
 * what is on the way or waits for a price, and what has no known cost and so earned nothing yet. With these every line
 * adds up. Empty if a figure is not known.
 */
interface Part { cents: number; words: string }
export function besides(line: Result): Part[] {
  const names = ["cost", "money_in", "of_which_refunds", "lost_result", "lost_cost", "sold_cost", "realized", "held_value", "held_cost_unpriced", "held_value_unknown_cost", "on_the_way_cost", "unassigned_cost"] as const;
  const cents = Object.fromEntries(names.map((name) => [name, centsOf(line[name]) ?? 0])) as Record<(typeof names)[number], number>;
  const result = centsOf(line.result);
  if (result === undefined) return [];
  const sold = cents.money_in - cents.of_which_refunds;
  const parts = [
    { cents: cents.lost_result + cents.lost_cost, words: "money back for lost copies" },
    { cents: cents.on_the_way_cost, words: "on the way" },
    { cents: cents.unassigned_cost, words: "waiting for a price" },
    { cents: cents.held_cost_unpriced, words: "paid for what has no price today" },
    { cents: -(cents.held_value_unknown_cost + sold - cents.sold_cost - cents.realized), words: "without a known cost" },
  ].filter((part) => part.cents !== 0);
  const whole = sold + cents.held_value - cents.cost + parts.reduce((all, part) => all + part.cents, 0);
  return whole === result ? parts : []; // never an addition that is wrong
}

/** The same for the cards of one collection: what makes the difference another one than "worth today, less cost". */
export function besidesHeld(line: Result): Part[] {
  const [cost, value, difference] = [line.held_cost, line.held_value, line.unrealized].map((one) => centsOf(one));
  if (cost === undefined || value === undefined || difference === undefined) return [];
  const parts = [
    { cents: centsOf(line.held_cost_unpriced) ?? 0, words: "paid for what has no price today" },
    { cents: -(centsOf(line.held_value_unknown_cost) ?? 0), words: "without a known cost" },
  ].filter((part) => part.cents !== 0);
  return value - cost + parts.reduce((all, part) => all + part.cents, 0) === difference ? parts : [];
}
export const partWords = (part: Part): string => `${signed(textOf(part.cents))} ${part.words}`;

const mark = (count: number, words: string) => (count > 0 ? [`${number(count)} ${words}`] : []);
const figure = (value: string | null | undefined, marks: string[]): Figure => ({ value, marks: value === null ? [] : marks });

/**
 * The three figures of a line, for rows, totals and sentences alike: paid, now or received, result. Nothing that is
 * unknown looks like 0 here, and nothing looks like a profit while no price is known for what is held.
 */
export function figuresOf(line: Result, scope: Scope): [Figure, Figure, Figure] {
  const { unknown, held_value: held } = line;
  const known = (value: string | null, missing: number) => (missing > 0 && (value === null || isZero(value)) ? null : value);
  const rate = unknown.money_in > 0 ? ["an exchange rate is missing"] : [];
  const isUnpriced = held === null && line.copies_held + line.packs_left > 0;
  if (scope === "time") {
    const isSold = line.copies_sold > 0;
    return [
      figure(known(line.money_out, unknown.money_out), mark(unknown.money_out, "without a price")),
      figure(known(line.money_in, unknown.money_in), rate),
      figure(!isSold ? undefined : unknown.copies_sold >= line.copies_sold ? null : line.realized, [...mark(unknown.copies_sold, "without a known cost"), ...rate]),
    ];
  }
  const estimated = line.estimated ? ["estimated"] : [];
  if (scope === "held") {
    const cost = known(line.held_cost, unknown.copies_held);
    const beside = isUnpriced ? [] : besidesHeld(line);
    return [
      figure(cost, mark(unknown.copies_held, "without a cost")),
      figure(held, mark(unknown.value_held, "without a price today")),
      figure(cost === null || isUnpriced ? null : line.unrealized, [...(unknown.copies_held + unknown.value_held > 0 ? ["not complete"] : []), ...estimated, ...beside.map(partWords)]),
    ];
  }
  const costless = Math.max(unknown.money_out, unknown.copies_held + unknown.copies_sold + unknown.copies_gone);
  const paid = known(line.cost, costless);
  const sold = known(line.money_in === null ? null : sum([line.money_in, textOf(-(centsOf(line.of_which_refunds) ?? 0))]), unknown.money_in);
  const parts = [sold, isUnpriced && (sold === null || isZero(sold)) ? null : held].filter((part) => part !== null);
  const now = parts.length === 0 || (isUnpriced && parts.every(isZero)) ? null : sum(parts);
  const isPartial = costless + unknown.value_held + unknown.money_in > 0;
  return [
    figure(paid, mark(costless, "without a cost")),
    figure(now, [...mark(unknown.value_held, "without a price today"), ...rate]),
    figure(isUnpriced || paid === null || now === null ? null : line.result, [...(line.provisional ? ["so far"] : []), ...(isPartial ? ["not complete"] : []), ...estimated, ...besides(line).map(partWords)]),
  ];
}
