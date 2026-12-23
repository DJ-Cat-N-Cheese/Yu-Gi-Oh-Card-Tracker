import type { components } from "../../api/schema";
import { longDate, money } from "../../data/money";
import { collectionName } from "../../data/openCollection";
import { insteadWords, missingWords, type Thing, withNote } from "../../data/orderWords";
import { plain } from "../../data/reading";

type Schemas = components["schemas"];
type Kind = NonNullable<Schemas["ImportInput"]["kind"]>;
type Draft = Schemas["ImportOut"];
type ImportRow = Schemas["RowOut"];
type RowFilter = Schemas["RowFilter"];
type Saves = Schemas["SavesOut"];

export const number = (value: number): string => value.toLocaleString("en-US");
export const some = (count: number, one: string, many = `${one}s`): string => `${number(count)} ${count === 1 ? one : many}`;
export const viewRows = (count: number): string => (count === 1 ? "View the row" : `View all ${number(count)} rows`);
export const copies = (count: number): string => some(count, "copy", "copies");

type RateUse = Draft["saves"]["rates"][number];
/** What the exchange rate of these prices is, and why that one. `perEuro`: empty if they do not all have the same. */
export function ratesUsed({ currency, basis, prices, day }: RateUse, perEuro: string): string {
  const what = `${some(prices, basis === "market" ? "market price" : "price")} in ${currency}`;
  const rate = perEuro ? `: 1 € = ${perEuro} ${currency}` : "";
  if (basis === "typed") return `${what}, with the rate you entered${rate}`;
  if (basis === "today") return `${what} without a date, so today's rate is used${rate}`;
  if (basis === "market") return `${what}, with today's rate${rate}`;
  return day ? `${what}, with the rate of ${longDate(day)}${rate}` : `${what}, each with the rate of its own day`;
}

/** The same for one row, short. */
export const rowRate = ({ basis, day }: NonNullable<ImportRow["unit_rate"]>, currency: string, perEuro: string): string =>
  `1 € = ${perEuro} ${currency}${basis === "typed" ? "" : basis === "today" ? " today, no date" : day ? ` on ${longDate(day)}` : ""}`;

export const KINDS: Record<Kind, string> = {
  cardmarket_order: "Cardmarket order", shop_order: "Order from another site", card_list: "Card list", csv: "Table", collection_backup: "Backup", scan_export: "Scan session",
};
export const isOrder = ({ source }: Pick<Draft, "source">): boolean => source.kind === "cardmarket_order" || source.kind === "shop_order";
export const titleOf = ({ source: { kind, filename } }: Pick<Draft, "source">): string => (kind === "cardmarket_order" || kind === "shop_order" ? KINDS[kind] : filename || "Pasted text");

const STEPS = { ordered: "Ordered", paid: "Paid", sent: "Sent", arrived: "Arrived" } as const;
/** What a document says about the way of an order. */
export function stepWords(moments: Partial<Record<string, string | null>>): (readonly [string, string])[] {
  return Object.entries(STEPS).flatMap(([step, label]) => (moments[step] ? [[label, `${longDate(moments[step])}${moments[step].includes("T") ? `, ${moments[step].slice(11, 16)}` : ""}`] as const] : []));
}
export const AGAIN = "This order was saved before";

/** `price` in the main unit, as text from the server. */
export const amount = (price: string, currency: string): string => money(Number(price), currency);

/** What cards that are there already get. */
const filledWords = ({ prices, new_prices: priced }: Saves): string => (priced > 0 ? `prices for ${some(priced, "card")}` : prices > 0 ? "dates" : "prices");

/** What the button does. */
export function saveLabel({ options: { mode }, saves, preview }: Pick<Draft, "options" | "saves" | "preview">): string {
  if (mode === "replace") return preview.before === 0 ? `Import ${copies(preview.after)}` : `Replace ${copies(preview.before)}`;
  if (mode === "subtract") return `Take away ${copies(saves.removed)}`;
  if (saves.copies > 0) return saves.prices > 0 ? `Save: ${saves.sealed > 0 ? copies(saves.copies) : some(saves.copies, "card")} added, ${filledWords(saves)}` : `Import ${copies(saves.copies)}`;
  if (saves.prices > 0 || (mode === "prices_only" && !saves.purchase)) return `Fill in ${filledWords(saves)}`;
  return saves.purchase ? "Save the order" : saves.new_storages > 0 ? `Create ${some(saves.new_storages, "storage")}` : "Import";
}

export function savedWords(saves: Saves, mode: Draft["options"]["mode"] = "add"): string {
  const parts = [
    saves.copies > 0 && `${copies(saves.copies)} added`,
    saves.removed > 0 && `${copies(saves.removed)} taken away`,
    saves.prices > 0 && (mode === "replace" ? `${some(saves.prices, "entry", "entries")} changed` : `${filledWords(saves)} filled in`),
    saves.expected > 0 && `${copies(saves.expected)} on the way`,
    saves.kept_storages > 0 && `${some(saves.kept_storages, "empty storage")} kept`,
  ].filter(Boolean);
  const text = parts.length > 0 ? parts.join(", ").replace(/^[a-z]/, (one) => one.toUpperCase()) : saves.purchase ? "Order saved" : "Import saved";
  return saves.open_rows > 0 ? `${text}. ${some(saves.open_rows, "row")} left to decide` : text;
}

/** The page asks about these in a place of their own, so the server's sentence is not repeated. */
export const askedElsewhere = (reason: string): boolean => reason.endsWith(" is already recorded.") || reason.startsWith(AGAIN) || reason.startsWith("You had this order before") || reason.startsWith("Say in which currency") || / (is|are) in [A-Z]{3}.*Enter the rate/.test(reason);

/** Parts of a long list. Only those with rows are offered. */
export const PARTS = ["new", "more", "changed", "decide", "unread", "same", "left", "check", "saved"] as const;
export type Part = (typeof PARTS)[number];

export const PART_WORDS: Record<Part, string> = {
  new: "New", more: "More copies", changed: "Changes", decide: "To decide", unread: "Not readable", same: "Nothing to do", left: "Left out", check: "Please check", saved: "Saved",
};

export const PART_FILTER: Record<Part, RowFilter> = {
  new: { status: ["new"] }, more: { status: ["adds_to_existing"] }, changed: { status: ["changes"] }, decide: { status: ["needs_decision"] }, unread: { status: ["unread"] },
  same: { status: ["skipped"], left_out: false }, left: { left_out: true }, check: { noted: true }, saved: { status: ["saved"] },
};

export function partCounts({ counts, saves }: Pick<Draft, "counts" | "saves">, noted: number): Record<Part, number> {
  const of = (status: keyof Draft["counts"]) => counts[status] ?? 0;
  return {
    new: of("new"), more: of("adds_to_existing"), changed: of("changes"), decide: of("needs_decision"), unread: of("unread"),
    same: Math.max(0, of("skipped") - saves.left_out), left: saves.left_out, check: noted, saved: of("saved"),
  };
}

export const isLeftOut = ({ status, reason }: Pick<ImportRow, "status" | "reason">): boolean => status === "skipped" && reason.startsWith("Left out by you");
export const isOpen = ({ status }: Pick<ImportRow, "status">): boolean => status === "needs_decision" || status === "unread";

/** In a few words what becomes of the row. The server's own sentence where a word would not say it. */
export function rowWords(row: Pick<ImportRow, "status" | "reason" | "before_quantity">): string {
  const own = row.reason.includes("arrived") || row.reason.startsWith("On its way");
  switch (row.status) {
    case "new": return own ? row.reason : "New";
    case "adds_to_existing": return own ? row.reason : `${copies(row.before_quantity ?? 0)} already`;
    case "saved": return "Saved";
    case "skipped": return row.reason === "Left out by you." ? "Left out" : row.reason;
    default: return row.reason;
  }
}

/** The question of an open row in a word or two; the whole reason stands in its window. */
export function askWords(row: Pick<ImportRow, "status" | "kind" | "reason" | "alternatives" | "alternatives_total" | "printing" | "product_alternatives">): string {
  if (row.kind === "unread") return "Not readable";
  if (row.kind === "sealed") return row.product_alternatives.length > 0 ? "Which product?" : "New product?";
  if (row.kind !== "card" || row.printing) return row.reason;
  return row.alternatives.length > 0 || row.alternatives_total > 0 ? "Which printing?" : "Not found";
}
/** What was not certain while reading. A price that can be read in two ways is left open, never guessed. */
export const checkWords = ({ notes, unit_amount: price }: Pick<ImportRow, "notes" | "unit_amount">): string => (price === null && notes.some((note) => note.startsWith("The price")) ? "Which price?" : "Please check");

/** What the rows of the file became. */
export function readWords(draft: Pick<Draft, "rows" | "counts">): string {
  const [decide, unread] = [draft.counts.needs_decision ?? 0, draft.counts.unread ?? 0];
  const open = [decide > 0 && `${number(decide)} to decide`, unread > 0 && `${number(unread)} not readable`].filter(Boolean);
  return open.length > 0 ? `${some(draft.rows, "row")} read: ${open.join(", ")}.` : draft.rows === 1 ? "The row is matched." : `All ${number(draft.rows)} rows are matched.`;
}

export const targetName = ({ options: { collection } }: Pick<Draft, "options">): string => (collection ? collectionName(collection) : "no collection yet");

/** Our names for the columns of a table, the usual ones first. */
export const FIELDS: readonly { id: string; label: string; more?: true }[] = [
  { id: "name", label: "Name" }, { id: "set_code", label: "Set code" }, { id: "rarity", label: "Rarity" }, { id: "quantity", label: "Copies" },
  { id: "language", label: "Language" }, { id: "condition", label: "Condition" }, { id: "first_edition", label: "1st Edition" }, { id: "purchase_price", label: "Price paid" },
  { id: "storage_location", label: "Storage" },
  { id: "purchase_date", label: "Bought on", more: true }, { id: "set_name", label: "Name of the set", more: true }, { id: "set_prefix", label: "Short name of the set", more: true },
  { id: "card_number", label: "Number in the set", more: true }, { id: "passcode", label: "Passcode", more: true }, { id: "card_id", label: "Card ID", more: true },
  { id: "image_id", label: "Artwork ID", more: true }, { id: "market_value", label: "Market price", more: true }, { id: "priced_quantity", label: "Copies with a price", more: true },
  { id: "comment", label: "Comment", more: true },
];
export const PRESETS: Record<string, string> = {
  custom: "Another program", cardmarket: "Cardmarket", tcgplayer: "TCGplayer", dragon_shield: "Dragon Shield", neuron: "Neuron", cardcluster: "Cardcluster",
};
export const SEPARATORS: Record<string, string> = { ",": "Comma", ";": "Semicolon", "\t": "Tab", "|": "Vertical line" };

/** An amount of the server, as text in the main unit, in cents and back. Not known stays not known. */
export const centsOf = (text: string | null): number | undefined => (text === null ? undefined : Math.round(Number(text) * 100));
/** An amount as it is kept, however it was typed; what cannot be read stays as it is. */
export const typedAmount = ({ value, text }: { value: number | null; text: string }): string => (value === null ? text.trim() : plain(value));
export const amountOf = (cents: number | null): string | null => (cents === null ? null : (cents / 100).toFixed(2));

type Had = Pick<ImportRow, "name" | "printing" | "language" | "condition" | "first_edition">;
const thingOf = ({ name, printing, language, condition, first_edition: first }: Had): Thing =>
  ({ name: printing?.name || name, code: printing?.set_code ?? "", rarity: printing?.rarity ?? "", language: language ?? "", condition: condition ?? "", first: printing ? first : undefined });

/** Copies that did not come. Why they did not is no matter of the page. */
export const goneOf = ({ not_received: lost }: Pick<ImportRow, "not_received">): number => lost.missing + lost.not_sent + lost.cancelled;

/** Which copies of an order are in the collection already, and what becomes of the others. "" if nobody said that they are. */
export function foundWords(row: Pick<ImportRow, "there" | "found" | "places" | "added_copies" | "arrived" | "kind" | "unpriced" | "similar" | "choose">, { mode, overwrite_prices: over }: Pick<Draft["options"], "mode" | "overwrite_prices">): string {
  if (row.kind !== "card" || row.arrived === 0 || (row.there ?? (mode === "prices_only" ? row.arrived : 0)) === 0) return "";
  if (row.there === null && row.added_copies > 0) return ""; // the mode was changed just now, and the rows are still those of before
  const isUnclear = row.choose.length > 0;
  const names = [...new Set((isUnclear ? [...row.places, ...row.choose] : row.places).map(({ storage }) => storage))].toSorted((a, b) => Number(a === null) - Number(b === null));
  const where = names.length > 2 ? `in ${names.length} places` : names.every((name) => name === null) ? "" : `in ${names.map((name) => name ?? "no storage").join(isUnclear ? " or " : " and ")}`;
  const found = row.found === 0 ? "Not found" : `${number(row.found)} of ${number(row.arrived)} found ${where}`.trim();
  if (row.added_copies === 0 && row.found > 0 && row.unpriced === 0 && !over) return `${found}, with a price already`;
  if (row.added_copies > 0) return `${found}, ${number(row.added_copies)} will be added`;
  if (isUnclear && over) return `${found}. Which ones are they?`;
  return row.similar > 0 ? `${found}, but ${number(row.similar)} with another condition, language or edition` : found;
}

/** Where one stack of a card lies. The slot is only named where the storage holds several. */
export const spotWords = ({ storage, position }: Pick<ImportRow["choose"][number], "storage" | "position">): string =>
  `${storage ?? "no storage"}${position === null ? "" : position === "" ? ", no slot" : `, slot ${position}`}`;

/** What came instead of what the order names, what was not there, and the money that came back. For copies that are missing the money stands beside the row. */
export function changeWords(row: Had & Pick<ImportRow, "was" | "added" | "note" | "not_received" | "refunded_on" | "quantity" | "unit_amount" | "currency">): string {
  const { was, not_received: lost, quantity } = row;
  const gone = goneOf(row);
  const instead = was ? insteadWords(thingOf(was), thingOf(row), was.replaced) : "";
  const parts = [
    row.added && "Added", instead, was && !instead && was.unit_amount !== row.unit_amount && was.unit_amount !== null && `${amount(was.unit_amount, row.currency)} on the order`,
    gone > 0 && missingWords(gone, quantity),
    gone === 0 && lost.refunded !== null && Number(lost.refunded) > 0 && `${amount(lost.refunded, row.currency)} back${row.refunded_on ? ` on ${longDate(row.refunded_on)}` : ""}`,
  ];
  return withNote(parts.filter(Boolean).join(", "), row.note);
}
