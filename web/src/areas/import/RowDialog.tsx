import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useId, useState } from "react";

import { ApiError } from "../../api/errors";
import { signOf } from "../../data/currency";
import { useFormStart } from "../../data/formStart";
import type { Library } from "../../data/library";
import { longDate } from "../../data/money";
import type { CardPrinting } from "../../data/printings";
import { plain } from "../../data/reading";
import { Button } from "../../ui/Button";
import { ChangedMeanwhile } from "../../ui/ChangedMeanwhile";
import { Chip } from "../../ui/Chip";
import { Dialog } from "../../ui/Dialog";
import { AmountField, DateField, Select, TextField } from "../../ui/Field";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { PrintingPicker } from "../../ui/PrintingPicker";
import { Stepper } from "../../ui/Stepper";
import { fieldsReady, useField } from "../../ui/useField";
import { useAmount, useDay } from "../../ui/useReadField";
import { type Draft, type ImportRow, type RowChange, rowPrintingsQuery, rowQuery, type SeenRow, useDraftChange } from "./data";
import { storageNames } from "./Options";
import { amount, amountOf, centsOf, isLeftOut, isOrder, typedAmount } from "./words";

interface Props { draft: Draft; library: Library | undefined }

/** One row in full: what the file says, what it was taken for, and everything that can be put right. */
export function RowDialog({ row, pages, onClose, ...rest }: Props & { row: number | undefined; pages: readonly { revision: number; rows: ImportRow[] }[] | undefined; onClose: () => void }) {
  const form = useId();
  const change = useDraftChange(rest.draft.id, onClose);
  // Asked for by itself: a row that was decided elsewhere may no longer belong to the list behind, and what is typed here stays.
  const { data, error } = useQuery({
    ...rowQuery(rest.draft.id, row ?? 0), enabled: row !== undefined,
    placeholderData: (): SeenRow | undefined => pages?.flatMap(({ revision, rows }) => rows.filter(({ id }) => id === row).map((one) => ({ revision, row: one })))[0],
  });
  const [last, setLast] = useState(data);
  if (row !== undefined && data && data !== last) setLast(data);
  const seen = row === undefined || !data ? last : data;
  const shown = row === undefined || seen?.row.id === row ? seen?.row : undefined;
  const out = shown && isLeftOut(shown);
  return (
    <Dialog
      open={row !== undefined && shown !== undefined} onClose={onClose} title={shown?.printing?.name || shown?.name || "Line"}
      actions={<>
        {shown && <Button look="quiet" disabled={change.busy} onClick={() => change.run({ row: shown.id, change: { exclude: !out } })}>{out ? "Take it in" : "Leave out"}</Button>}
        <Button onClick={onClose}>Cancel</Button>
        <Button look="main" type="submit" form={form} busy={change.busy}>Keep</Button>
      </>}
    >
      {error instanceof ApiError && error.status === 404 && <Note kind="warn">This line is not in the import any more. The file was read again.</Note>}
      {shown && <Form key={shown.id} id={form} row={shown} revision={seen!.revision} change={change} onNothing={onClose} {...rest} />}
    </Dialog>
  );
}

const printingId = (one: { card_id: number; variant_id: string | null }) => `${one.card_id}/${one.variant_id}`;
type Kind = "card" | "sealed" | "accessory";
const NEW = "\nnew";

/** The row in the form of its fields, to see what was changed here and what elsewhere. */
const fieldsOf = (row: ImportRow) => ({
  kind: (row.kind === "sealed" || row.kind === "accessory" ? row.kind : "card") as Kind,
  printing: row.printing ? printingId(row.printing) : "",
  product: row.new_product ? NEW : (row.product?.id ?? ""),
  name: row.name, condition: row.condition ?? "Near Mint", language: row.language ?? "EN", edition: row.first_edition, storage: row.storage ?? "",
  copies: row.quantity > 0 ? `${row.quantity}` : "",
  price: textOf(row.unit_amount), market: textOf(row.market_amount), bought: row.purchase_date ?? "", refunded: textOf(row.not_received.refunded),
  missing: row.not_received.missing, not_sent: row.not_received.not_sent, cancelled: row.not_received.cancelled,
});
const textOf = (from: string | null): string => (from === null ? "" : plain(centsOf(from)!));
const printingWords = (one: CardPrinting | null): string => (one ? [one.name, one.set_code, one.rarity].filter(Boolean).join(", ") : "");

function Form({ id, row, revision, draft, library, change, onNothing }: Props & { id: string; row: ImportRow; revision: number; change: ReturnType<typeof useDraftChange>; onNothing: () => void }) {
  const order = isOrder(draft) || draft.options.record_purchase;
  const [kind, setKind] = useState<Kind>(row.kind === "sealed" || row.kind === "accessory" ? row.kind : "card");
  const own = row.printing?.card_id ?? row.alternatives[0]?.card_id ?? null;
  const now = row.printing ? printingId(row.printing) : "";
  const [chosen, setChosen] = useState<CardPrinting | null>(row.printing);
  const productNow = row.new_product ? NEW : (row.product?.id ?? "");
  const [forEqual, setForEqual] = useState(false);
  const [product, setProduct] = useState(productNow);
  const [name, setName] = useState(row.name);
  const [condition, setCondition] = useState(row.condition ?? "Near Mint");
  const [language, setLanguage] = useState(row.language ?? "EN");
  const [edition, setEdition] = useState(row.first_edition);
  const [storage, setStorage] = useState(row.storage ?? "");
  const [lost, setLost] = useState({ missing: row.not_received.missing, not_sent: row.not_received.not_sent, cancelled: row.not_received.cancelled });
  const count = useField(row.quantity > 0 ? `${row.quantity}` : "", (text) => (/^[1-9]\d{0,4}$/.test(text.trim()) ? undefined : "Enter how many copies"));
  const sign = signOf(row.currency);
  const price = useAmount({ currency: sign, strict: true, optional: true, start: centsOf(row.unit_amount) });
  const market = useAmount({ currency: signOf(row.market_currency), strict: true, optional: true, start: centsOf(row.market_amount) });
  const bought = useDay({ past: true, optional: true, start: row.purchase_date ?? undefined });
  const refunded = useAmount({ currency: sign, strict: true, optional: true, start: centsOf(row.not_received.refunded) });

  const ofRow = useQuery({ ...rowPrintingsQuery(draft.id, row.id), enabled: kind === "card" && own !== null });
  const [picker, setPicker] = useState(0); // it keeps its own choice, so for another one it starts anew
  const form = useFormStart(fieldsOf(row), {
    kind, printing: chosen ? printingId(chosen) : "", product, name, condition, language, edition, storage, copies: count.value.trim(),
    price: typedAmount(price), market: typedAmount(market), bought: bought.value ?? bought.text.trim(), refunded: typedAmount(refunded), ...lost,
  }, (put) => {
    if (put.kind !== undefined) setKind(put.kind);
    if (put.printing !== undefined) {
      setChosen(row.printing);
      setPicker((before) => before + 1);
    }
    if (put.product !== undefined) setProduct(put.product);
    if (put.name !== undefined) setName(put.name);
    if (put.condition !== undefined) setCondition(put.condition);
    if (put.language !== undefined) setLanguage(put.language);
    if (put.edition !== undefined) setEdition(put.edition);
    if (put.storage !== undefined) setStorage(put.storage);
    if (put.copies !== undefined) count.set(put.copies);
    if (put.price !== undefined) price.set(put.price);
    if (put.market !== undefined) market.set(put.market);
    if (put.bought !== undefined) bought.set(put.bought && longDate(put.bought));
    if (put.refunded !== undefined) refunded.set(put.refunded);
    setLost((all) => ({ missing: put.missing ?? all.missing, not_sent: put.not_sent ?? all.not_sent, cancelled: put.cancelled ?? all.cancelled }));
  });
  const offered = own === null ? [] : [...row.alternatives, ...(ofRow.data ?? [])];

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (change.problem?.saved === "unknown") return change.again(); // first it has to be known
    if (!form.isClear()) return;
    if (!fieldsReady(event.currentTarget, [count, price, ...(kind === "card" ? [market, bought] : []), refunded])) return;
    const what: RowChange = {
      ...(kind === "card" && chosen && printingId(chosen) !== now && { printing: { card_id: chosen.card_id, variant_id: chosen.variant_id! }, for_equal: forEqual }),
      ...(kind === "sealed" && product !== productNow && (product === NEW ? { new_product: row.proposed_product ?? row.new_product } : product && { product_id: product })),
      ...(kind !== row.kind && !(kind === "card" && chosen) && !(kind === "sealed" && product) && { kind }),
      ...(kind !== "card" && name.trim() !== row.name && { name: name.trim() }),
      ...(Number(count.value) !== row.quantity && { quantity: Number(count.value) }),
      ...(kind === "card" && condition !== (row.condition ?? "Near Mint") && { condition }),
      ...(kind !== "accessory" && language !== (row.language ?? "EN") && { language }),
      ...(kind === "card" && edition !== row.first_edition && { first_edition: edition }),
      ...(kind === "card" && storage !== (row.storage ?? "") && { storage: storage || null }),
      ...(price.value !== (centsOf(row.unit_amount) ?? null) && { unit_amount: amountOf(price.value) }),
      ...(kind === "card" && market.value !== (centsOf(row.market_amount) ?? null) && { market_amount: amountOf(market.value) }),
      ...(kind === "card" && bought.value !== row.purchase_date && { purchase_date: bought.value }),
      ...(refunded.value !== (centsOf(row.not_received.refunded) ?? null) && { refunded: amountOf(refunded.value) }),
      ...(["missing", "not_sent", "cancelled"] as const).filter((one) => lost[one] !== row.not_received[one]).reduce((sum, one) => ({ ...sum, [one]: lost[one] }), {}),
    };
    if (Object.keys(what).length === 0) return onNothing();
    change.run({ row: row.id, change: what, revision });
  };
  const names = [...new Set([...storageNames(draft, library), ...(row.storage ? [row.storage] : [])])];
  const usual = draft.options.default_storage;
  return (
    <form id={id} className="import-form" onSubmit={submit} noValidate>
      <p className="import-source"><span className="small">Line {row.id} of the file</span>{row.source_text}</p>
      {(row.status === "needs_decision" || row.status === "unread") && <Note kind="warn">{row.reason}</Note>}
      {row.notes.length > 0 && <Note>{row.notes.join(" ")}</Note>}
      {(row.kind === "unread" || row.kind !== kind) && (
        <Select label="This is" value={kind} onChange={({ target }) => setKind(target.value as Kind)}><option value="card">A card</option><option value="sealed">A sealed product</option><option value="accessory">An accessory, e.g. sleeves</option></Select>
      )}
      {kind === "card" && (
        <PrintingPicker key={picker} library={library} start={row.printing} offered={offered} offersLoading={ofRow.isLoading} language={row.language} onChoose={setChosen} />
      )}
      {kind === "card" && row.equal_rows > 0 && <div><Chip on={forEqual} onChange={setForEqual}>Also for {row.equal_rows === 1 ? "the equal line" : `${row.equal_rows} equal lines`}</Chip></div>}
      {kind === "sealed" && (
        <Select label="Product" value={product} onChange={({ target }) => setProduct(target.value)}>
          {product === "" && <option value="" disabled>Choose the product</option>}
          {[...new Map([...(row.product ? [row.product] : []), ...row.product_alternatives].map((one) => [one.id, one])).values()].map((one) => <option key={one.id} value={one.id}>{one.name}</option>)}
          {(row.proposed_product ?? row.new_product) && <option value={NEW}>New product: {(row.new_product ?? row.proposed_product)!.name}</option>}
        </Select>
      )}
      {kind === "accessory" && <TextField label="Name" autoComplete="off" value={name} onChange={({ target }) => setName(target.value)} />}
      <div className="import-pair">
        <TextField label="Copies" inputMode="numeric" autoComplete="off" {...count.props} />
        <AmountField label="Price per copy" hint={row.priced_copies < row.quantity && row.unit_amount !== null ? `Known for ${row.priced_copies} of ${row.quantity}` : undefined} {...price.props} />
      </div>
      {kind === "card" && (
        <div className="import-pair">
          <DateField label="Bought on" {...bought.props} />
          <AmountField label="Market price" {...market.props} />
        </div>
      )}
      {kind !== "accessory" && (
        <div className="import-pair">
          <Select label="Language" value={language} onChange={({ target }) => setLanguage(target.value)}>{library ? library.vocabulary.languages.map(({ id: value, label }) => <option key={value} value={value}>{label}</option>) : <option>{language}</option>}</Select>
          {kind === "card" && <Select label="Edition" value={edition ? "first" : "unlimited"} onChange={({ target }) => setEdition(target.value === "first")}><option value="unlimited">Unlimited</option><option value="first">1st Edition</option></Select>}
        </div>
      )}
      {kind === "card" && (
        <div className="import-pair">
          <Select label="Condition" value={condition} onChange={({ target }) => setCondition(target.value)}>{library ? library.vocabulary.conditions.map(({ id: value, label }) => <option key={value} value={value}>{label}</option>) : <option>{condition}</option>}</Select>
          <Select label="Storage" value={storage} onChange={({ target }) => setStorage(target.value)}><option value="">{usual ? `The usual one, ${usual}` : "No storage"}</option>{names.map((one) => <option key={one} value={one}>{one}</option>)}</Select>
        </div>
      )}
      {order && (
        <fieldset className="import-lost">
          <legend>Did not arrive</legend>
          {([["missing", "Missing"], ["not_sent", "Not sent"], ["cancelled", "Cancelled"]] as const).map(([one, label]) => (
            <div key={one}><span>{label}</span><Stepper label={label} value={lost[one]} max={Math.max(0, Number(count.value) || 0)} onChange={(value) => setLost({ ...lost, [one]: value })} /></div>
          ))}
          <AmountField label="Money back" hint={row.not_received.suggested_refund ? `They cost ${amount(row.not_received.suggested_refund, row.currency)}` : undefined} {...refunded.props} />
        </fieldset>
      )}
      {row.edited.length > 0 && <div><Button look="quiet" small disabled={change.busy} onClick={() => change.run({ row: row.id, change: { reset: true }, revision })}>Back to what the file says</Button></div>}
      <ChangedMeanwhile
        form={form}
        fields={{
          kind: ["Kind", (value) => ({ card: "Card", sealed: "Sealed product", accessory: "Accessory" })[value]],
          printing: ["Printing", (value) => printingWords([row.printing, chosen, ...offered].find((one) => one && printingId(one) === value) ?? null)],
          product: ["Product", (value) => (value === NEW ? "New product" : ([row.product, ...row.product_alternatives].find((one) => one?.id === value)?.name ?? value))],
          name: ["Name"], condition: ["Condition"], language: ["Language"], edition: ["Edition", (first) => (first ? "1st Edition" : "Unlimited")],
          storage: ["Storage", (value) => value || (usual ? `The usual one, ${usual}` : "No storage")],
          copies: ["Copies"], price: ["Price per copy"], market: ["Market price"], bought: ["Bought on", (value) => (/^\d{4}-/.test(value) ? longDate(value) : value)], refunded: ["Money back"],
          missing: ["Missing"], not_sent: ["Not sent"], cancelled: ["Cancelled"],
        }}
      />
      <NotSavedNote change={change} />
    </form>
  );
}
