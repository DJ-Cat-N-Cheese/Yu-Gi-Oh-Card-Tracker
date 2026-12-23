import "./OrderChange.css";

import { useQuery } from "@tanstack/react-query";
import { type FormEvent, type ReactNode, useState } from "react";

import { signOf } from "../data/currency";
import type { Library } from "../data/library";
import { money, today } from "../data/money";
import type { CardPrinting } from "../data/printings";
import { productsQuery } from "../data/products";
import { AmountField, CheckBox, DateField, RadioList, Select, TextField } from "./Field";
import { Icon } from "./Icon";
import { Note } from "./Note";
import { PrintingPicker } from "./PrintingPicker";
import { Segmented } from "./Segmented";
import { Stepper } from "./Stepper";
import { fieldsReady, useField } from "./useField";
import { useAmount, useDay } from "./useReadField";

export type ItemKind = "card" | "sealed" | "accessory";
/** A card, a sealed product or something else, as somebody holds it. */
export interface Item {
  kind: ItemKind;
  printing: CardPrinting | null;
  /** Id and name of a sealed product. */
  product: { id: string; name: string } | null;
  /** Of something else. */
  name: string;
  /** Empty: nobody said it. */
  language: string;
  condition: string;
  first: boolean | null;
}
export const NEW_ITEM: Item = { kind: "card", printing: null, product: null, name: "", language: "EN", condition: "Near Mint", first: false };
export const itemName = ({ kind, printing, product, name }: Item): string => (kind === "card" ? printing?.name : kind === "sealed" ? product?.name : name) ?? "";

/** A line of an order as it is now. Amounts are cents. */
export interface Line {
  item: Item;
  /** Copies that somebody has or waits for: they can be another card than ordered. */
  here: number;
  /** Copies that can still turn out as missing. */
  ordered: number;
  each: number | null;
  all: number | null;
  /** What came back for them already. `null`: not known in this currency. */
  back?: number | null;
}
export type Fate = "change" | "replace" | "gone";
/** What became of the copies of a line. What is undefined stays as it is. */
export interface LineChange {
  what: Fate;
  copies: number;
  item?: Item | undefined;
  each?: number | undefined;
  back?: number | undefined;
  day?: string | undefined;
  note: string;
}
export interface Addition { item: Item; copies: number; each: number | null; note: string }
export interface Money { kind: "tip" | "refund" | "other"; cents: number; day: string; line?: string | undefined; note: string }


const idOf = (printing: CardPrinting | null) => (printing ? `${printing.card_id}/${printing.variant_id}` : "");
const same = (one: Item, other: Item) =>
  one.kind === other.kind && (one.kind === "card" ? idOf(one.printing) === idOf(other.printing) : one.kind === "sealed" ? one.product?.id === other.product?.id : one.name.trim() === other.name.trim());
const alike = (one: Item, other: Item) => same(one, other) && one.language === other.language && one.condition === other.condition && one.first === other.first;
const missing = (item: Item): string | undefined =>
  item.kind === "card" ? (item.printing?.variant_id ? undefined : "Choose the card and its printing.") : item.kind === "sealed" ? (item.product ? undefined : "Choose the product.") : item.name.trim() ? undefined : "Enter what it is.";

interface FormProps<Value> {
  id: string;
  library: Library | undefined;
  currency: string;
  /** The day of the order: nothing about it is older. */
  ordered: string | null;
  onDone: (value: Value) => void;
  /** Whatever stops this from being saved. */
  children?: ReactNode;
}

/** The choice of one item. `fresh`: another card than `item`, searched for from the start. `onlyThis`: another card is chosen elsewhere. */
function ItemFields({ item, library, fresh = false, onlyThis = false, onChange }: { item: Item; library: Library | undefined; fresh?: boolean; onlyThis?: boolean; onChange: (item: Item) => void }) {
  const [start] = useState(fresh ? null : item.printing);
  const products = useQuery({ ...productsQuery, enabled: item.kind === "sealed" });
  if (item.kind === "accessory") return <TextField label="Name" placeholder="Sleeves" autoComplete="off" value={item.name} onChange={({ target }) => onChange({ ...item, name: target.value })} />;
  const known = [...new Map([...(item.product ? [item.product] : []), ...(products.data ?? []).map(({ product }) => product)].map((one) => [one.id, one])).values()];
  return (
    <>
      {item.kind === "card" ? <PrintingPicker library={library} start={start} onlyThis={onlyThis && start !== null} language={item.language || null} onChoose={(printing) => onChange({ ...item, printing })} />
        : products.data?.length === 0 ? <Note>There are no sealed products yet. Create one under Sealed products, then it can be chosen here.</Note> : (
          <Select label="Product" value={item.product?.id ?? ""} onChange={({ target }) => onChange({ ...item, product: known.find(({ id }) => id === target.value) ?? null })}>
            <option value="" disabled>{products.data ? "Choose the product" : "Loading the products"}</option>
            {known.map(({ id, name }) => <option key={id} value={id}>{name}</option>)}
          </Select>
        )}
      <div className="order-pair">
        <Select label="Language" value={item.language} onChange={({ target }) => onChange({ ...item, language: target.value })}>
          {!item.language && <option value="">Not said</option>}
          {library?.vocabulary.languages.map(({ id, label }) => <option key={id} value={id}>{label}</option>) ?? <option>{item.language}</option>}
        </Select>
        {item.kind === "card" && <>
          <Select label="Condition" value={item.condition} onChange={({ target }) => onChange({ ...item, condition: target.value })}>
            {!item.condition && <option value="">Not said</option>}
            {library?.vocabulary.conditions.map(({ id, label }) => <option key={id} value={id}>{label}</option>) ?? <option>{item.condition}</option>}
          </Select>
          <Select label="Edition" value={item.first === null ? "" : item.first ? "1st" : "unlimited"} onChange={({ target }) => onChange({ ...item, first: target.value === "1st" })}>
            {item.first === null && <option value="">Not said</option>}
            <option value="unlimited">Unlimited</option><option value="1st">1st Edition</option>
          </Select>
        </>}
      </div>
    </>
  );
}

const NAMES: Record<Fate, string> = { change: "Different", replace: "Other card", gone: "Missing" };
const REPLACE: Record<ItemKind, string> = { card: "Other card", sealed: "Other product", accessory: "Other item" };

/** One line: it came differently, something else came, or it was not there. */
export function LineForm({ id, library, currency, ordered, line, before, day: usual, onDone, onNothing, children }: FormProps<LineChange> & {
  line: Line;
  /** What was said about it already and is changed now. */
  before?: LineChange | undefined;
  /** When money came back, unless somebody says otherwise. */
  day: string;
  /** Pressed without any difference. */
  onNothing: () => void;
}) {
  const { item: now } = line;
  const hasFacts = now.kind !== "accessory";
  const [what, setWhat] = useState<Fate>(before?.what ?? (line.here === 0 ? "gone" : hasFacts ? "change" : "replace"));
  const [changed, setChanged] = useState<Item>((before?.what === "change" && before.item) || now);
  const [other, setOther] = useState<Item>((before?.what === "replace" && before.item) || { ...now, printing: null, product: null, name: "" });
  const [price, setPrice] = useState<"keep" | "back" | "other">(before?.each !== undefined ? "other" : before?.back !== undefined ? "back" : "keep");
  const most = what === "gone" ? line.ordered : line.here;
  const [count, setCount] = useState<number>();
  const copies = Math.min(count ?? (before?.what === what ? before.copies : most), most);
  const [late, setLate] = useState(before?.what === "gone" && before.back === undefined);
  const [problem, setProblem] = useState<string>();
  const [note, setNote] = useState(before?.note ?? "");
  const sign = signOf(currency);
  const part = line.all === null ? null : copies === line.ordered ? line.all : line.each === null ? null : line.each * copies;
  const due = part === null || line.back === null ? null : Math.max(0, part - Math.round(((line.back ?? 0) * copies) / line.ordered));
  const each = useAmount({ currency: sign, strict: true, start: before?.each ?? line.each ?? undefined });
  const back = useAmount({ currency: sign, strict: true, start: before?.what === "gone" ? undefined : before?.back, check: (cents) => (cents === 0 ? "Enter what came back" : undefined) });
  // All of it, until somebody types something else; it follows the number of copies.
  const gone = useAmount({ currency: sign, strict: true, optional: true, start: before?.what === "gone" ? before.back : undefined });
  const [typed, setTyped] = useState(before?.what === "gone");
  const day = useDay({ past: true, start: before?.day ?? usual, check: (one) => (ordered && one < ordered ? "This is before the order" : undefined) });

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const said = note.trim();
    if (what === "gone") {
      const cents = typed ? gone.value : due;
      if (!late && !fieldsReady(event.currentTarget, [...(typed ? [gone] : []), ...(cents ? [day] : [])])) return;
      return onDone({ what, copies, note: said, ...(!late && cents && { back: cents, day: day.value! }) });
    }
    const item = what === "replace" ? other : changed;
    const wrong = what === "change" && same(item, now) ? undefined : missing(item);
    setProblem(wrong);
    if (wrong || !fieldsReady(event.currentTarget, [...(price === "other" ? [each] : []), ...(price === "back" ? [back, day] : [])])) return;
    const isOther = item.printing?.card_id !== now.printing?.card_id;
    const result: LineChange = {
      what: what === "replace" || isOther ? "replace" : "change", copies, note: said, ...(!alike(item, now) && { item }),
      ...(price === "other" && each.value !== line.each && { each: each.value! }), ...(price === "back" && { back: back.value!, day: day.value! }),
    };
    if (what === "replace" && same(item, now)) return setProblem("This is what was ordered. Choose what came instead.");
    if (!result.item && result.each === undefined && result.back === undefined) return before || said ? setProblem("Say what is different.") : onNothing();
    onDone(result);
  };
  const choose = (next: Fate) => {
    setWhat(next);
    setCount(undefined);
    setProblem(undefined);
  };
  return (
    <form id={id} className="order-form" noValidate onSubmit={submit}>
      {line.here > 0 && (
        <Segmented
          label="What changed" value={what} onChange={choose}
          options={(["change", "replace", "gone"] as const).filter((one) => one !== "change" || hasFacts).map((value) => ({ value, label: value === "replace" ? REPLACE[now.kind] : NAMES[value] }))}
        />
      )}
      {what === "change" && <ItemFields key="change" onlyThis item={changed} library={library} onChange={(item) => { setChanged(item); setProblem(undefined); }} />}
      {what === "replace" && <ItemFields key="replace" fresh={other.printing === null} item={other} library={library} onChange={(item) => { setOther(item); setProblem(undefined); }} />}
      {most > 1 && <div className="order-count"><span>Copies, of {most}</span><Stepper label={what === "gone" ? "Copies missing" : "Copies"} min={1} max={most} value={copies} onChange={setCount} /></div>}
      {what === "gone" ? (
        <>
          {!late && (
            <div className="order-pair order-when">
              {typed ? <AmountField label="Money back" {...gone.props} />
                : <AmountField label="Money back" {...gone.props} value={due === null ? "" : (due / 100).toFixed(2)} onChange={(event) => { setTyped(true); gone.props.onChange(event); }} />}
              <DateField label="On" {...day.props} />
            </div>
          )}
          <CheckBox label="Not back yet" checked={late} onChange={({ target }) => setLate(target.checked)} />
        </>
      ) : (
        <>
          <RadioList
            label="Price" value={price} onChange={setPrice}
            options={[
              { value: "keep", label: part === null ? "Not known, as before" : `Same price, ${money(part / 100, currency)}` },
              ...(part ? [{ value: "back" as const, label: "Part of it came back" }] : []), { value: "other", label: "Another price" },
            ]}
          />
          {price === "back" && <div className="order-pair order-when"><AmountField label="Money back" {...back.props} /><DateField label="On" {...day.props} /></div>}
          {price === "other" && <AmountField label={copies > 1 ? "Price per copy" : "Price"} {...each.props} />}
        </>
      )}
      <TextField label="Note" autoComplete="off" maxLength={300} value={note} onChange={({ target }) => setNote(target.value)} />
      <div role="alert">{problem && <Note kind="bad">{problem}</Note>}</div>
      {children}
    </form>
  );
}

/** The money for copies that did not come. `due`: what they cost, in cents. */
export function RefundForm({ id, currency, ordered, due, before, day: usual, onDone, children }: Omit<FormProps<{ cents: number; day: string }>, "library"> & { due: number | null; before?: { cents: number; day: string | null } | undefined; day: string }) {
  const back = useAmount({ currency: signOf(currency), strict: true, start: before?.cents ?? due ?? undefined, check: (cents) => (cents === 0 ? "Enter what came back" : undefined) });
  const day = useDay({ past: true, start: before?.day ?? usual, check: (one) => (ordered && one < ordered ? "This is before the order" : undefined) });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (fieldsReady(event.currentTarget, [back, day])) onDone({ cents: back.value!, day: day.value! });
  };
  return (
    <form id={id} className="order-form" noValidate onSubmit={submit}>
      <div className="order-pair order-when"><AmountField label="Money back" {...back.props} /><DateField label="On" {...day.props} /></div>
      {children}
    </form>
  );
}

const KINDS: { value: ItemKind; label: string }[] = [{ value: "card", label: "Card" }, { value: "sealed", label: "Sealed" }, { value: "accessory", label: "Other" }];

/** Something that came in addition: a gift, or what the document does not name. */
export function AdditionForm({ id, library, currency, before, onDone, children }: Omit<FormProps<Addition>, "ordered"> & { before?: Addition | undefined }) {
  const [item, setItem] = useState(before?.item ?? NEW_ITEM);
  const [note, setNote] = useState(before?.note ?? "");
  const [problem, setProblem] = useState<string>();
  const count = useField(`${before?.copies ?? 1}`, (text) => (/^[1-9]\d{0,4}$/.test(text.trim()) ? undefined : "Enter how many copies"));
  const each = useAmount({ currency: signOf(currency), strict: true, optional: true, start: before?.each ?? undefined });
  const change = (next: Item) => { setItem(next); setProblem(undefined); };
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const wrong = missing(item);
    setProblem(wrong);
    if (wrong || !fieldsReady(event.currentTarget, [count, each])) return;
    onDone({ item: { ...item, name: item.name.trim() }, copies: Number(count.value), each: each.value, note: note.trim() });
  };
  return (
    <form id={id} className="order-form" noValidate onSubmit={submit}>
      {!before && <Segmented label="Kind of item" value={item.kind} options={KINDS} onChange={(kind) => change({ ...item, kind })} />}
      <ItemFields key={item.kind} item={item} library={library} onChange={change} />
      <div className="order-pair">
        <TextField label="Copies" inputMode="numeric" autoComplete="off" {...count.props} />
        <AmountField label="Price per copy" hint="0 for a gift. Empty: not known" {...each.props} />
      </div>
      <TextField label="Note" autoComplete="off" maxLength={300} value={note} onChange={({ target }) => setNote(target.value)} />
      <div role="alert">{problem && <Note kind="bad">{problem}</Note>}</div>
      {children}
    </form>
  );
}

const MONEY = [{ value: "tip", label: "Tip" }, { value: "refund", label: "Refund" }, { value: "other", label: "Other" }] as const;

/** `lines`: those the money can be for; without them it is for the whole order. */
export function MoneyForm({ id, currency, ordered, before, day: usual, lines, paid, onDone, children }: Omit<FormProps<Money>, "library"> & {
  before?: Money | undefined; day: string; lines?: readonly { id: string; label: string }[];
  /** What the order comes to without this, in cents. */
  paid: number | null;
}) {
  const [kind, setKind] = useState<Money["kind"]>(before?.kind ?? "tip");
  const [cheaper, setCheaper] = useState((before?.cents ?? 0) < 0);
  const [line, setLine] = useState(before?.line ?? "");
  const [note, setNote] = useState(before?.note ?? "");
  const amount = useAmount({ currency: signOf(currency), strict: true, start: before && Math.abs(before.cents), check: (cents) => (cents === 0 ? "Enter an amount above 0" : undefined) });
  const day = useDay({ past: true, start: before?.day ?? usual, check: (one) => (ordered && one < ordered ? "This is before the order" : undefined) });
  const lower = kind === "refund" || (kind === "other" && cheaper);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [amount, day])) return;
    onDone({ kind, cents: kind === "other" && cheaper ? -amount.value! : amount.value!, day: day.value!, note: note.trim(), ...(line && { line }) });
  };
  return (
    <form id={id} className="order-form" noValidate onSubmit={submit}>
      <Segmented label="What it is" value={kind} options={MONEY} onChange={setKind} />
      {kind === "other" && <Segmented label="Dearer or cheaper" value={cheaper ? "less" : "more"} options={[{ value: "more", label: "Costs more" }, { value: "less", label: "Costs less" }]} onChange={(value) => setCheaper(value === "less")} />}
      <div className="order-pair order-when"><AmountField label="Amount" {...amount.props} /><DateField label="Date" {...day.props} /></div>
      {lines && lines.length > 0 && (
        <Select label="For" value={line} onChange={({ target }) => setLine(target.value)}>
          <option value="">The whole order, shared among its items</option>
          {lines.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
        </Select>
      )}
      <TextField label="Note" autoComplete="off" maxLength={300} value={note} onChange={({ target }) => setNote(target.value)} />
      {paid !== null && amount.value !== null && <Sums currency={currency} before={paid} now={paid + (lower ? -amount.value : amount.value)} />}
      {children}
    </form>
  );
}

/** What was paid until now and with the changes, in cents. `document`: what the order itself says. */
export function Sums({ currency, document, documentLabel = "On the PDF", before, now }: { currency: string; document?: number | null; documentLabel?: string; before: number | null; now: number | null }) {
  const words = (cents: number | null) => (cents === null ? "not known" : money(cents / 100, currency));
  return (
    <dl className="order-sums">
      {document !== undefined && document !== null && <div><dt>{documentLabel}</dt><dd>{words(document)}</dd></div>}
      <div><dt><b>You paid</b></dt><dd>{before !== now && <><s className="order-was">{words(before)}</s> </>}<b>{words(now)}</b></dd></div>
    </dl>
  );
}

/** At the end of a row that opens its window. The row itself is the button. */
export const Changeable = () => <span className="order-more" aria-hidden="true"><span>Change</span><Icon name="forward" /></span>;
export const wasOrdered = (text: ReactNode) => <s className="order-was">{text}</s>;
/** Today, but for an order of long ago the day that is known. */
export const dayFor = (day: string | null | undefined): string => day?.slice(0, 10) ?? today();
