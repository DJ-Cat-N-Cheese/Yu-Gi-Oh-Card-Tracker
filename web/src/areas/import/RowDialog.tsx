import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useId, useMemo, useState } from "react";

import type { Library } from "../../data/library";
import { Artworks } from "../../ui/Artworks";
import { Button } from "../../ui/Button";
import { Combobox } from "../../ui/Combobox";
import { Dialog } from "../../ui/Dialog";
import { AmountField, DateField, Select, TextField } from "../../ui/Field";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Stepper } from "../../ui/Stepper";
import { fieldsReady, useField } from "../../ui/useField";
import { useAmount, useDay } from "../../ui/useReadField";
import { cardPrintingsQuery, type Draft, type ImportRow, type RowChange, rowPrintingsQuery, useDraftChange } from "./data";
import { SIGNS, storageNames } from "./Options";
import { amount, amountOf, centsOf, isLeftOut, isOrder } from "./words";

interface Props { draft: Draft; library: Library | undefined }

/** One row in full: what the file says, what it was taken for, and everything that can be put right. */
export function RowDialog({ row, onClose, ...rest }: Props & { row: ImportRow | undefined; onClose: () => void }) {
  const form = useId();
  const change = useDraftChange(rest.draft.id, onClose);
  // A row that was decided may no longer belong to the list behind; its window stays until it is closed.
  const [last, setLast] = useState(row);
  if (row && row !== last) setLast(row);
  const shown = row ?? last;
  const out = shown && isLeftOut(shown);
  return (
    <Dialog
      open={row !== undefined} onClose={onClose} title={shown?.printing?.name || shown?.name || "Line"}
      actions={<>
        {shown && <Button look="quiet" disabled={change.busy} onClick={() => change.run({ row: shown.id, change: { exclude: !out } })}>{out ? "Take it in" : "Leave out"}</Button>}
        <Button onClick={onClose}>Cancel</Button>
        <Button look="main" type="submit" form={form} busy={change.busy}>Keep</Button>
      </>}
    >
      {shown && <Form key={shown.id} id={form} row={shown} change={change} onNothing={onClose} {...rest} />}
    </Dialog>
  );
}

const printingId = (one: { card_id: number; variant_id: string | null }) => `${one.card_id}/${one.variant_id}`;
type Kind = "card" | "sealed" | "accessory";
const NEW = "\nnew";

function Form({ id, row, draft, library, change, onNothing }: Props & { id: string; row: ImportRow; change: ReturnType<typeof useDraftChange>; onNothing: () => void }) {
  const order = isOrder(draft) || draft.options.record_purchase;
  const [kind, setKind] = useState<Kind>(row.kind === "sealed" || row.kind === "accessory" ? row.kind : "card");
  const own = row.printing?.card_id ?? row.alternatives[0]?.card_id ?? null;
  const [card, setCard] = useState<number | null>(own);
  const [searching, setSearching] = useState(own === null);
  const now = row.printing ? printingId(row.printing) : "";
  const [printing, setPrinting] = useState(now);
  const productNow = row.new_product ? NEW : (row.product?.id ?? "");
  const [product, setProduct] = useState(productNow);
  const [name, setName] = useState(row.name);
  const [condition, setCondition] = useState(row.condition ?? "Near Mint");
  const [language, setLanguage] = useState(row.language ?? "EN");
  const [edition, setEdition] = useState(row.first_edition);
  const [storage, setStorage] = useState(row.storage ?? "");
  const [lost, setLost] = useState({ missing: row.not_received.missing, not_sent: row.not_received.not_sent, cancelled: row.not_received.cancelled });
  const count = useField(row.quantity > 0 ? `${row.quantity}` : "", (text) => (/^[1-9]\d{0,4}$/.test(text.trim()) ? undefined : "Enter how many copies"));
  const sign = SIGNS[row.currency] ?? row.currency;
  const price = useAmount({ currency: sign, strict: true, optional: true, start: centsOf(row.unit_amount) });
  const market = useAmount({ currency: SIGNS[row.market_currency] ?? row.market_currency, strict: true, optional: true, start: centsOf(row.market_amount) });
  const bought = useDay({ past: true, optional: true, start: row.purchase_date ?? undefined });
  const refunded = useAmount({ currency: sign, strict: true, optional: true, start: centsOf(row.not_received.refunded) });

  const cards = useMemo(() => library?.cards.id.map((cardId, at) => ({ value: `${cardId}`, label: library.cards.name[at]! })).toSorted((a, b) => (a.label < b.label ? -1 : 1)) ?? [], [library]);
  const ofRow = useQuery({ ...rowPrintingsQuery(draft.id, row.id), enabled: kind === "card" && card !== null && card === own });
  const ofCard = useQuery({ ...cardPrintingsQuery(card ?? 0), enabled: kind === "card" && card !== null && card !== own });
  const all = card === own ? [...new Map([...(row.printing ? [row.printing] : []), ...row.alternatives, ...(ofRow.data ?? [])].map((one) => [printingId(one), one])).values()] : (ofCard.data ?? []).filter(({ variant_id: variant }) => variant !== null);
  const several = new Set(all.map(({ card_id: one }) => one)).size > 1;
  const images = several ? [] : [...new Set(all.map(({ image_id: image }) => image))].flatMap((image) => image ?? []);
  const chosen = all.find((one) => printingId(one) === printing);
  const [artwork, setArtwork] = useState<number | null>(null);
  const shows = chosen?.image_id ?? artwork;
  const options = all.filter(({ image_id: image }) => images.length < 2 || shows === null || image === null || image === shows);
  const show = (image: number) => {
    setArtwork(image);
    const same = all.find((one) => one.image_id === image && one.set_code === chosen?.set_code && one.rarity === chosen.rarity);
    setPrinting(same ? printingId(same) : "");
  };

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [count, price, ...(kind === "card" ? [market, bought] : []), refunded])) return;
    const what: RowChange = {
      ...(kind === "card" && chosen && printing !== now && { printing: { card_id: chosen.card_id, variant_id: chosen.variant_id! } }),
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
    change.run({ row: row.id, change: what });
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
      {kind === "card" && <>
        {searching && <Combobox label="Card" options={cards} value={card === null ? null : `${card}`} placeholder="Name of the card" onChange={(value) => { setCard(value === null ? null : Number(value)); setPrinting(""); setArtwork(null); }} />}
        <Artworks images={images} value={shows} onChange={show} />
        {card !== null && (
          <Select label="Printing" value={printing} onChange={({ target }) => setPrinting(target.value)}>
            {printing === "" && <option value="" disabled>{ofRow.isLoading || ofCard.isLoading ? "Loading the printings" : "Choose the printing"}</option>}
            {options.map((one) => (
              <option key={printingId(one)} value={printingId(one)}>{[several && one.name, one.set_code, one.rarity, images.length > 1 && shows === null && typeof one.image_id === "number" && `artwork ${images.indexOf(one.image_id) + 1}`].filter(Boolean).join(", ")}</option>
            ))}
          </Select>
        )}
        {!searching && <div><Button look="quiet" small onClick={() => setSearching(true)}>It is another card</Button></div>}
      </>}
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
      {row.edited.length > 0 && <div><Button look="quiet" small disabled={change.busy} onClick={() => change.run({ row: row.id, change: { reset: true } })}>Back to what the file says</Button></div>}
      <NotSavedNote change={change} />
    </form>
  );
}
