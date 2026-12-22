import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import { api, take } from "../../api/client";
import type { Library } from "../../data/library";
import { useOpenLibrary } from "../../data/openLibrary";
import { step, useHeld, useLedgerChange } from "../../data/openings";
import { fold } from "../../data/text";
import { Button } from "../../ui/Button";
import { Combobox } from "../../ui/Combobox";
import { Dialog } from "../../ui/Dialog";
import { Select, TextArea, TextField } from "../../ui/Field";
import { Fold } from "../../ui/Fold";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { fieldsReady, useField } from "../../ui/useField";
import { useCopies } from "./CopiesFields";
import { type Copies, inputOf, type ProductChange, type ProductInput, saveProduct, useFresh } from "./data";
import { countOf, hasPacks, type Product, type ProductType, TYPES } from "./words";

const FORM = "sealed-product";
export const wholeNumber = (from: number, optional: boolean) => (text: string) => {
  if (text.trim() === "") return optional ? undefined : "Enter a number";
  return /^\d{1,4}$/.test(text.trim()) && Number(text) >= from && Number(text) <= 1000 ? undefined : `Enter a number from ${from} to 1000`;
};
export const numberOf = (text: string): number | null => (text.trim() === "" ? null : Number(text));

const shown = (value: number | null | undefined) => (typeof value === "number" ? `${value}` : "");

/** What makes a product: also for a storage of the old kind that becomes one. */
export function useProductForm(start: ProductInput, products: readonly Product[]) {
  const name = useField(start.name, (text) => (text.trim() ? undefined : "Enter a name"));
  const [type, setType] = useState<ProductType>(start.type);
  const [sets, setSets] = useState<readonly string[]>(start.set_codes ?? []);
  const packs = useField(shown(start.packs_per_box), wholeNumber(0, true));
  const cards = useField(shown(start.cards_per_pack), wholeNumber(1, true));
  const fixed = useField(shown(start.fixed_count), wholeNumber(0, true));
  const boxes = useField(shown(start.boxes_per_case), wholeNumber(1, true));
  const [contains, setContains] = useState(start.contains_product_id ?? "");
  const [note, setNote] = useState(start.note ?? "");
  const [named, setNamed] = useState(start.name !== "");
  const isCase = type === "case";
  const suggest = (codes: readonly string[], kind: ProductType, library: Library | undefined) => {
    if (named) return;
    const set = library?.sets.find(({ code }) => code === codes[0]);
    if (set) name.set(kind === "booster_pack" || kind === "booster_box" ? `${set.name}, ${TYPES[kind].toLowerCase()}` : set.name);
  };
  const value: ProductInput = {
    ...start, name: name.value.trim(), type, set_codes: [...sets], note: note.trim(),
    packs_per_box: hasPacks(type) ? numberOf(packs.value) : (start.packs_per_box ?? null),
    cards_per_pack: hasPacks(type) || type === "booster_pack" ? numberOf(cards.value) : (start.cards_per_pack ?? null),
    fixed_count: isCase || type === "booster_pack" ? (start.fixed_count ?? null) : numberOf(fixed.value),
    boxes_per_case: isCase ? numberOf(boxes.value) : null, contains_product_id: isCase ? contains || null : start.type === "case" ? null : (start.contains_product_id ?? null), // of a display: its packs
  };
  return {
    fields: [name, ...(hasPacks(type) ? [packs, cards, fixed] : type === "booster_pack" ? [cards] : isCase ? [boxes] : [fixed])], value,
    view: (library: Library | undefined) => {
      const options = library?.sets.map(({ id, code, name: label, released }) => ({ value: id, label, detail: [code, released?.slice(0, 4)].filter(Boolean).join(", ") })) ?? [];
      const add = (id: string | null) => {
        const code = library?.sets.find((set) => set.id === id)?.code;
        const next = code ? [code] : [];
        setSets(next);
        suggest(next, type, library);
      };
      return (
        <>
          <Select label="Type" value={type} onChange={({ target }) => { setType(target.value as ProductType); suggest(sets, target.value as ProductType, library); }}>
            {Object.entries(TYPES).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </Select>
          <Combobox label="Set" placeholder="Name or code" options={options} value={library?.sets.find(({ code }) => code === sets[0])?.id ?? null} onChange={add} />
          <TextField label="Name" autoComplete="off" maxLength={200} {...name.props} onChange={(event) => { setNamed(event.target.value !== ""); name.props.onChange(event); }} />
          <Fold title={<>Contents <small>asked when you open one</small></>} open={start.name !== ""}>
            <div className="sealed-pair">
              {hasPacks(type) && <TextField label="Packs" inputMode="numeric" {...packs.props} />}
              {(hasPacks(type) || type === "booster_pack") && <TextField label="Cards per pack" inputMode="numeric" {...cards.props} />}
              {isCase ? <TextField label="Displays in it" inputMode="numeric" {...boxes.props} />
                : type !== "booster_pack" && <TextField label={hasPacks(type) ? "Cards besides the packs" : "Cards in it"} hint={hasPacks(type) ? "Promos that lie in every one" : undefined} inputMode="numeric" {...fixed.props} />}
              {isCase && (
                <Select label="Which display" value={contains} onChange={({ target }) => setContains(target.value)}>
                  <option value="">Not said</option>
                  {products.filter(({ product }) => product.type !== "case").map(({ product }) => <option key={product.id} value={product.id}>{product.name}</option>)}
                </Select>
              )}
            </div>
            <TextArea label="Note" rows={2} maxLength={2000} value={note} onChange={({ target }) => setNote(target.value)} />
          </Fold>
        </>
      );
    },
  };
}

interface Addition { input: ProductInput; copies: Copies; known: string | undefined; round: number }
/** `done`: its changes so far, for one Undo of everything. */
interface Made { round: number; id: string; revision: string; input: ProductInput; done: string[] }
const EMPTY: ProductInput = { name: "", type: "booster_box", set_codes: [], note: "" };

/** A new product with its first copies, or what is known about one. */
export function ProductDialog({ open, product, products, onClose }: { open: boolean; product: Product | undefined; products: readonly Product[]; onClose: (added?: string) => void }) {
  const client = useQueryClient();
  // It is there after the first of two requests. If its copies are refused, the next try only corrects it.
  const made = useRef<Made>(undefined);
  const [madeIn, setMadeIn] = useState<number>();
  const [round, setRound] = useState(0); // each opened window makes a product of its own
  const [sent, setSent] = useState<Addition>();
  const keep = (next: Made) => { made.current = next; setMadeIn(next.round); };
  const add = useLedgerChange(
    async ({ input, copies, known, round: mine }: Addition, key) => {
      const there = made.current?.round === mine ? made.current : undefined;
      if (!known && !there) {
        const { product: { product: { id }, revision }, operation_id: done } = await take(api.POST("/api/v1/sealed/products", { body: input, headers: step(key, "product") }));
        keep({ id, revision, input, round: mine, done: done ? [done] : [] });
      } else if (there && JSON.stringify(there.input) !== JSON.stringify(input)) {
        const { id, revision: seen, done: before } = there;
        const { product: { revision }, operation_id: done } = await saveProduct({ id, revision: seen, input }, step(key, "change"));
        keep({ id, revision, input, round: mine, done: done ? [...before, done] : before });
      }
      const id = known ?? made.current!.id;
      const stock = await take(api.POST("/api/v1/sealed/products/{product_id}/stock", { params: { path: { product_id: id } }, body: copies, headers: step(key, "stock") }));
      return { operation_id: stock.operation_id, operation_ids: [...(known ? [] : made.current!.done), stock.operation_id].flatMap((done) => done ?? []), warnings: stock.warnings, id };
    },
    ({ input, copies }) => `Added ${copies.quantity > 1 ? `${copies.quantity} × ` : ""}${input.name}`, (saved) => onClose(saved?.id),
  );
  const isLocked = !product && add.problem?.saved === "unknown";
  const isMade = madeIn === round;
  const isOut = add.busy || isLocked; // on its way, or nobody knows: a window that is opened again is still about this one
  useFresh(open, () => { if (!isOut) setRound(round + 1); });
  const close = () => {
    if (isMade) void client.invalidateQueries({ queryKey: ["sealed"] });
    onClose();
  };
  const save = (input: ProductInput, copies: Copies, known: string | undefined) => {
    if (isLocked) return add.again();
    const wanted = { input, copies, known: isMade ? undefined : known, round };
    setSent(wanted);
    add.run(wanted);
  };
  const change = useLedgerChange(
    saveProduct, ({ input }: ProductChange) => `Changed ${input.name}`, () => onClose(),
  );
  return (
    <Dialog
      open={open} onClose={close} title={product ? "Change product" : "Add product"}
      actions={<><Button onClick={close}>Cancel</Button><Button look="main" type="submit" form={FORM} busy={add.busy || change.busy}>{product ? "Save" : "Add"}</Button></>}
    >
      <NotSavedNote change={product ? change : add} />
      {!product && isMade && add.problem?.saved === "no" && <p className="small" role="status">The product is there, but it has no copies yet. Correct them here, and they are added to it.</p>}
      {product ? <Change product={product} products={products} onSave={(input) => change.run({ id: product.product.id, revision: product.revision, input })} />
        : <Add products={products} sent={isOut ? sent : undefined} isLocked={isLocked} onSave={save} />}
    </Dialog>
  );
}

function Change({ product, products, onSave }: { product: Product; products: readonly Product[]; onSave: (input: ProductInput) => void }) {
  const { library } = useOpenLibrary();
  const form = useProductForm(inputOf(product.product), products);
  return (
    <form id={FORM} className="sealed-form" noValidate onSubmit={(event) => { event.preventDefault(); if (fieldsReady(event.currentTarget, form.fields)) onSave(form.value); }}>
      {form.view(library)}
    </form>
  );
}

function Add({ products, sent, isLocked, onSave }: { products: readonly Product[]; sent: Addition | undefined; isLocked: boolean; onSave: (input: ProductInput, copies: Copies, known: string | undefined) => void }) {
  const { library } = useOpenLibrary();
  const form = useProductForm(sent?.input ?? EMPTY, products);
  const copies = useCopies(true, sent?.copies);
  const known = products.find(({ product }) => product.type === form.value.type && fold(product.name) === fold(form.value.name));
  return (
    <form id={FORM} className="sealed-form" noValidate onSubmit={(event) => { event.preventDefault(); if (isLocked || fieldsReady(event.currentTarget, [...form.fields, ...copies.fields])) onSave(form.value, copies.value, known?.product.id); }}>
      <fieldset className="sealed-lock" disabled={isLocked}>
      {form.view(library)}
      {known && !isLocked && <p className="small" role="status">You have this product{known.stock.sealed > 0 && ` (${countOf(known.stock.sealed, "copy", "copies")})`}. These copies are added to it.</p>}
      {copies.view(library)}
      </fieldset>
    </form>
  );
}

const STOCK = "sealed-stock";
/** More copies of a product that is there. */
export function StockDialog({ open, product: chosen, onClose }: { open: boolean; product: Product | undefined; onClose: () => void }) {
  const [sent, setSent] = useState<Copies>();
  const add = useLedgerChange(
    ({ id, copies }: { id: string; name: string; copies: Copies }, key) => take(api.POST("/api/v1/sealed/products/{product_id}/stock", { params: { path: { product_id: id } }, body: copies, headers: key })),
    ({ name, copies }) => `Added ${copies.quantity} × ${name}`, () => onClose(),
  );
  const product = useHeld(chosen, add);
  const isLocked = add.problem?.saved === "unknown";
  const save = (copies: Copies) => {
    if (isLocked) return add.again();
    setSent(copies);
    add.run({ id: product!.product.id, name: product!.product.name, copies });
  };
  return (
    <Dialog
      open={open} onClose={onClose} title={`More of ${product?.product.name ?? "it"}`}
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={STOCK} busy={add.busy}>Add</Button></>}
    >
      <NotSavedNote change={add} />
      {product && <Stock sent={isLocked ? sent : undefined} isLocked={isLocked} onSave={save} />}
    </Dialog>
  );
}

function Stock({ sent, isLocked, onSave }: { sent: Copies | undefined; isLocked: boolean; onSave: (copies: Copies) => void }) {
  const { library } = useOpenLibrary();
  const copies = useCopies(true, sent);
  return (
    <form id={STOCK} className="sealed-form" noValidate onSubmit={(event) => { event.preventDefault(); if (isLocked || fieldsReady(event.currentTarget, copies.fields)) onSave(copies.value); }}>
      <fieldset className="sealed-lock" disabled={isLocked}>{copies.view(library)}</fieldset>
    </form>
  );
}
