import type { components } from "../../api/schema";
import { insteadWords, missingWords, type Thing, thingOf, withNote } from "../../data/orderWords";
import { type Addition, type Item, itemName, type Line, type LineChange, type Money } from "../../ui/OrderChange";
import { amount, centsOf, dayWords, isZero, number, textOf } from "./words";

type Schemas = components["schemas"];
type EntryLine = Schemas["LineDetail"];
export type OrderChange = Schemas["OrderChange"];

/** What somebody wants to be different, until it is saved. */
export type Wanted = { line: string; change: LineChange } | { add: Addition } | { money: Money };

export function itemOf({ item, label, image_id: image }: Pick<EntryLine, "item" | "label" | "image_id">): Item {
  const kind = item?.kind === "card" || item?.kind === "sealed" ? item.kind : "accessory";
  const thing = item ? thingOf(item) : { name: label, code: "", rarity: "", language: "", condition: "", first: undefined };
  const [card = "", variant] = item?.key.split("/") ?? [];
  return {
    kind, name: thing.name || label, product: kind === "sealed" ? { id: item!.key, name: thing.name || label } : null, language: thing.language, condition: thing.condition, first: thing.first ?? null,
    printing: kind === "card" ? { card_id: Number(card), variant_id: variant ?? null, name: thing.name || label, set_code: thing.code, rarity: thing.rarity, image_id: image } : null,
  };
}

export const stillThere = ({ quantity, never_came: never }: Pick<EntryLine, "quantity" | "never_came">): number => quantity - never;

export function lineOf(line: EntryLine, currency: string): Line {
  const there = stillThere(line);
  const each = centsOf(line.unit_amount) ?? null;
  // Of copies that never came, the money is not theirs.
  const back = line.gone.filter(({ reason, amount: of }) => reason === "refund" && of !== null && !isZero(of));
  return { item: itemOf(line), back: back.every((one) => one.currency === currency) ? back.reduce((sum, one) => sum + (centsOf(one.amount!) ?? 0), 0) : null, here: there, ordered: there, each, all: there === line.quantity ? (centsOf(line.amount) ?? null) : each === null ? null : each * there };
}

type To = Schemas["ItemWanted"];
const cardOf = ({ printing }: Item): string => `card:${printing!.card_id}/${printing!.variant_id}`;
/** Only what is different from `was`; for something new also what it is. */
function toOf(item: Item, was?: Item): To | undefined {
  const isOther = was === undefined || item.kind !== was.kind || (item.kind === "card" ? !was.printing || cardOf(item) !== cardOf(was) : item.kind === "sealed" ? item.product!.id !== was.product?.id : item.name !== was.name);
  const to: Partial<To> = {
    ...(isOther && (item.kind === "card" ? { item: cardOf(item) } : item.kind === "sealed" ? { item: `sealed:${item.product!.id}` } : { name: item.name.trim() })),
    ...(item.kind !== "accessory" && item.language && (isOther || item.language !== was.language) && { language: item.language }),
    ...(item.kind === "card" && item.condition && (isOther || item.condition !== was.condition) && { condition: item.condition }),
    ...(item.kind === "card" && item.first !== null && (isOther || item.first !== was.first) && { first_edition: item.first }),
  };
  return Object.keys(to).length > 0 ? { kind: item.kind, ...to } : undefined;
}

/** For the server, in this order. */
export function changesOf(wanted: readonly Wanted[], lines: readonly EntryLine[]): OrderChange[] {
  return wanted.map((one): OrderChange => {
    if ("add" in one) {
      const { item, copies, each, note } = one.add;
      return { do: "add", to: toOf(item)!, quantity: copies, price: textOf(each), note };
    }
    if ("money" in one) {
      const { kind, cents, day, line, note } = one.money;
      return { do: kind, amount: textOf(cents), date: day, line: line ?? null, note };
    }
    const { what, copies, item, each, back, day, note } = one.change;
    const money = { ...(back !== undefined && { refund: textOf(back) }), ...(day && { date: day }), note };
    if (what === "gone") return { do: "remove", line: one.line, quantity: copies, ...money };
    const line = lines.find(({ id }) => id === one.line);
    const to = item && toOf(item, what === "change" && line ? itemOf(line) : undefined);
    if (!to && each === undefined) return { do: "refund", line: one.line, amount: textOf(back ?? 0), date: day ?? null, note };
    return { do: what, line: one.line, quantity: copies, ...(to && { to }), ...(each !== undefined && { price: textOf(each) }), ...money };
  });
}

type Gone = EntryLine["gone"][number];
/** Every amount that came back for a line. */
export const moneyBack = ({ gone }: Pick<EntryLine, "gone">): (Gone & { amount: string })[] => gone.filter((one): one is Gone & { amount: string } => one.amount !== null && !isZero(one.amount));

/** What is already different about a line, in words. */
export function lineChanges(line: EntryLine, currency: string): string[] {
  const now = line.item && thingOf(line.item);
  const came = line.gone.filter(({ reason }) => reason !== "refund");
  return [
    ...line.changes.map((one) => {
      if (one.kind === "added") return withNote("Added", one.note);
      if (one.kind === "amount") return `${one.note || "Other costs"}, ${Number(one.amount) > 0 ? "+" : ""}${amount(one.amount, currency)}`;
      const words = one.was && now ? insteadWords(thingOf(one.was), now, one.kind === "replaced") : "";
      return withNote(words || (one.was_amount !== null ? `${amount(one.was_amount, currency)} until ${dayWords(one.date)}` : "Price added"), one.note);
    }),
    // The money for copies that are missing stands beside the line.
    ...(line.never_came > 0 ? [withNote(missingWords(line.never_came, line.quantity), came.map(({ note }) => (note === "Not available" ? "" : note)).filter(Boolean).join(". "))]
      : moneyBack(line).map((one) => withNote(`${amount(one.amount, one.currency)} back on ${dayWords(one.date)}`, one.note))),
  ].filter(Boolean);
}

/** What will be different about it. */
export function wantedWords(line: EntryLine, { what, copies, item, back, each, note }: LineChange, currency: string): string {
  const all = stillThere(line);
  const instead = item && line.item ? insteadWords(thingOfItem(itemOf(line)), thingOfItem(item), what === "replace") : what === "replace" && item ? `Instead of ${itemOf(line).name}` : "";
  const parts = [
    what === "gone" ? "Missing" : instead, each !== undefined && !instead && `${amount(line.unit_amount, currency)} until now`, back !== undefined && `${amount(textOf(back), currency)} back`,
  ].filter(Boolean).join(", ");
  return withNote(copies < all ? `${number(copies)} of ${number(all)}: ${parts}` : parts, note);
}
const thingOfItem = (one: Item): Thing => ({ name: itemName(one), code: one.printing?.set_code ?? "", rarity: one.printing?.rarity ?? "", language: one.language, condition: one.condition, first: one.first ?? undefined });
