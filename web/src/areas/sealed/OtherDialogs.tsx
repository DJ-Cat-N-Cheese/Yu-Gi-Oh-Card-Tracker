import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import type { components } from "../../api/schema";
import { storagePhoto } from "../../data/addresses";
import { collectionName } from "../../data/openCollection";
import { useOpenLibrary } from "../../data/openLibrary";
import { onceKnown, useHeld, useLedgerChange } from "../../data/openings";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Select, TextField } from "../../ui/Field";
import { LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { ProductPicture } from "../../ui/ProductPicture";
import { List, Row } from "../../ui/Row";
import { fieldsReady, useField } from "../../ui/useField";
import { useCopies } from "./CopiesFields";
import { inputOf, type OldStorage, type ProductChange, proposalQuery, saveProduct, useFresh } from "./data";
import { useProductForm } from "./ProductDialog";
import { closedLots, countOf, lotText, type Product } from "./words";

type FixedCard = components["schemas"]["FixedCard"];
type Conversion = components["schemas"]["Conversion"];
interface Common { open: boolean; onClose: () => void }

const OLD = "sealed-old";
export const oldKey = ({ collection, storage }: OldStorage): string => `${collection}/${storage}`;
/** Storages of the old kind, each with its own answer. Nothing is changed by itself. */
export function OldStorages({ storages, onMove }: { storages: readonly OldStorage[]; onMove: (key: string) => void }) {
  const keep = useLedgerChange(
    ({ collection, storage }: Pick<OldStorage, "collection" | "storage">, key) => take(api.POST("/api/v1/sealed/old-storages/keep", { body: { collection, storage }, headers: key })),
    ({ storage }) => `${storage} stays a storage`, undefined, ["collections"],
  );
  const several = new Set(storages.map(({ collection }) => collection)).size > 1;
  return (
    <section className="sealed-section sealed-old" aria-label="Storages of the old kind">
      <NotSavedNote change={keep} />
      {storages.length > 0 && (
        <>
          <p>{storages.length === 1 ? "This storage has" : "These storages have"} the old kind “Sealed product”.</p>
          <List label="Storages of the old kind">
            {storages.map((one) => (
              <Row
                key={oldKey(one)} title={one.storage} {...(one.image_path && { before: <ProductPicture own={storagePhoto(one.collection, one.storage, one.image_path)} codes={one.proposal.set_codes ?? []} name={one.storage} /> })} detail={[several && collectionName(one.collection), one.cards > 0 ? `holds ${countOf(one.cards, "card")}` : "holds no cards"].filter(Boolean).join(", ")}
                actions={<span className="sealed-buttons">
                  <Button small busy={keep.busy} onClick={() => keep.run({ collection: one.collection, storage: one.storage })}>Keep as storage<span className="sr">: {one.storage}</span></Button>
                  <Button small onClick={() => onMove(oldKey(one))}>Move to Sealed<span className="sr">: {one.storage}</span></Button>
                </span>}
              />
            ))}
          </List>
        </>
      )}
    </section>
  );
}

/** A storage of the old type becomes a product with its copies. One at a time, never by itself. */
export function OldStorageDialog({ open, storage: chosen, products, onClose }: Common & { storage: OldStorage | undefined; products: readonly Product[] }) {
  const convert = useLedgerChange(
    (body: Conversion, key) => take(api.POST("/api/v1/sealed/old-storages/convert", { body, headers: key })), ({ storage: name }) => `${name} is a sealed product now`, () => onClose(), ["collections"],
  );
  const storage = useHeld(chosen, convert);
  return (
    <Dialog
      open={open} onClose={onClose} title={storage?.storage ?? "Old storage"}
      actions={<><Button onClick={onClose}>Not now</Button><Button look="main" type="submit" form={OLD} busy={convert.busy}>Move to Sealed</Button></>}
    >
      <NotSavedNote change={convert} />
      {storage && <OldForm key={oldKey(storage)} storage={storage} products={products} onSave={onceKnown(convert)} />}
    </Dialog>
  );
}

function OldForm({ storage, products, onSave }: { storage: OldStorage; products: readonly Product[]; onSave: (body: Conversion) => void }) {
  const { library } = useOpenLibrary();
  const [known, setKnown] = useState(storage.product_id ?? "");
  const form = useProductForm(storage.proposal, products);
  const copies = useCopies(false);
  const save = () => {
    const { quantity, date, total, currency, fx_rate: rate, language } = copies.value;
    onSave({ collection: storage.collection, storage: storage.storage, ...(known ? { product_id: known } : { new_product: form.value }), quantity, date, total: total ?? null, currency, fx_rate: rate ?? null, language: language ?? null });
  };
  return (
    <form id={OLD} className="sealed-form" noValidate onSubmit={(event) => { event.preventDefault(); if (fieldsReady(event.currentTarget, [...(known ? [] : form.fields), ...copies.fields])) save(); }}>
      <p className="small">{storage.cards > 0 ? `${countOf(storage.cards, "card")} in it stay where they are; the storage becomes a box.` : "The storage goes, the product comes."}{storage.image_path && " Its photo comes along."}</p>
      {products.length > 0 && (
        <Select label="Product" value={known} onChange={({ target }) => setKnown(target.value)}>
          <option value="">New product</option>
          {products.map(({ product }) => <option key={product.id} value={product.id}>{product.name}</option>)}
        </Select>
      )}
      {!known && form.view(library)}
      {copies.view(library)}
    </form>
  );
}

/** One case becomes its displays, each with its share of the price. */
export function UnpackDialog({ open, product: asked, onClose }: Common & { product: Product | undefined }) {
  const unpack = useLedgerChange(
    ({ id, lot: from }: { id: string; name: string; lot: string | undefined }, key) => take(api.POST("/api/v1/sealed/products/{product_id}/unpack", { params: { path: { product_id: id } }, body: { ...(from && { lot_id: from }) }, headers: key })),
    ({ name }) => `Unpacked ${name}`, () => onClose(),
  );
  const isLocked = unpack.problem?.saved === "unknown";
  const product = useHeld(asked, unpack);
  const lots = closedLots(product?.stock.lots ?? []);
  const [chosen, setLot] = useState("");
  useFresh(open, () => { if (!isLocked) setLot(""); });
  const lot = lots.find(({ id }) => id === chosen) ?? lots[0];
  const boxes = product?.product.boxes_per_case;
  const isKnown = product?.missing.length === 0;
  return (
    <Dialog
      open={open} onClose={onClose} title={`Unpack ${product?.product.name ?? "it"}?`}
      actions={<><Button onClick={onClose}>Cancel</Button>{isKnown && <Button look="main" busy={unpack.busy} onClick={() => onceKnown(unpack)({ id: product.product.id, name: product.product.name, lot: lot?.id })}>Unpack</Button>}</>}
    >
      <NotSavedNote change={unpack} />
      <p>{isKnown && boxes ? `It becomes ${countOf(boxes, "closed display")}, each with the same share of the price.` : "First say with Change how many displays are in it, and which."}</p>
      {lots.length > 1 && <Select label="Which copy" disabled={isLocked} value={lot?.id ?? ""} onChange={({ target }) => setLot(target.value)}>{lots.map((one) => <option key={one.id} value={one.id}>{lotText(one)}</option>)}</Select>}
    </Dialog>
  );
}

const LISTED = "sealed-listed";
const keyOf = ({ item }: FixedCard) => `${item.key}/${JSON.stringify(item.facets ?? {})}`;
/** Which cards lie in every copy, so that they can be ticked off instead of scanned. */
export function ContentsDialog({ open, product, onClose }: Common & { product: Product | undefined }) {
  const save = useLedgerChange(
    saveProduct, ({ input }: ProductChange) => `${input.name}: ${countOf(input.fixed_cards?.length ?? 0, "card")} listed`, () => onClose(),
  );
  return (
    <Dialog
      open={open} onClose={onClose} title={`Cards in every ${product?.product.name ?? "copy"}`}
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={LISTED} busy={save.busy}>Save the list</Button></>}
    >
      <NotSavedNote change={save} />
      {product && <Listed product={product} onSave={(cards) => save.run({ id: product.product.id, revision: product.revision, input: { ...inputOf(product.product), fixed_cards: cards } })} />}
    </Dialog>
  );
}

function Listed({ product: { product }, onSave }: { product: Product; onSave: (cards: FixedCard[]) => void }) {
  const { data, error, refetch } = useQuery(proposalQuery(product.id));
  const saved = product.fixed_cards ?? [];
  const [flipped, setFlipped] = useState<ReadonlySet<string>>(new Set());
  if (!data) return error ? <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note> : <LoadingRows count={4} label="Loading the cards" />;
  const all = [...new Map([...data.cards, ...saved].map((card) => [keyOf(card), card])).values()];
  const mine = new Set(saved.map(keyOf));
  // The first time every card is proposed, unless the set has more than lie in a copy. Later what was saved counts.
  const isAll = typeof product.fixed_count !== "number" || product.fixed_count === 0 || all.reduce((sum, { quantity }) => sum + quantity, 0) <= product.fixed_count;
  const starts = (card: FixedCard) => (mine.size === 0 ? isAll : mine.has(keyOf(card)));
  const on = (card: FixedCard) => flipped.has(keyOf(card)) !== starts(card);
  const flip = (key: string) => setFlipped((before) => {
    const next = new Set(before);
    if (!next.delete(key)) next.add(key);
    return next;
  });
  const chosen = all.filter(on);
  const count = chosen.reduce((sum, { quantity }) => sum + quantity, 0);
  return (
    <form id={LISTED} onSubmit={(event) => { event.preventDefault(); onSave(chosen); }}>
      {data.note && <p className="small">{data.note}</p>}
      {all.length === 0 ? <p>The catalog lists no cards for its sets. Scan the cards when you open it.</p> : (
        <>
          <p className="small" role="status">{product.fixed_count ? `${count} of ${countOf(product.fixed_count, "card")}` : countOf(count, "card")}</p>
          <List label="Cards in every copy">
            {all.map((card) => {
              const name = card.item.label || card.item.key;
              return <Row key={keyOf(card)} title={name} figure={card.quantity > 1 ? `${card.quantity} ×` : undefined} select={{ name, checked: on(card), onChange: () => flip(keyOf(card)) }} />;
            })}
          </List>
        </>
      )}
    </form>
  );
}

const STORED = "sealed-stored";
/** In the owner's words, because a sealed product lies in no storage of a collection. */
export function StoredDialog({ open, product, onClose }: Common & { product: Product | undefined }) {
  const save = useLedgerChange(saveProduct, ({ input }: ProductChange) => (input.stored_in ? `${input.name}: ${input.stored_in}` : `${input.name}: no place`), () => onClose());
  return (
    <Dialog
      open={open} onClose={onClose} title={`Where is ${product?.product.name ?? "it"} stored?`}
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={STORED} busy={save.busy}>Save</Button></>}
    >
      <NotSavedNote change={save} />
      {product && <Stored product={product} onSave={(place) => save.run({ id: product.product.id, revision: product.revision, input: { ...inputOf(product.product), stored_in: place } })} />}
    </Dialog>
  );
}

function Stored({ product: { product }, onSave }: { product: Product; onSave: (place: string) => void }) {
  const place = useField(product.stored_in ?? "", () => undefined);
  return (
    <form id={STORED} className="sealed-form" noValidate onSubmit={(event) => { event.preventDefault(); onSave(place.value.trim()); }}>
      <TextField label="Place" hint="For example: top shelf, left" autoComplete="off" maxLength={200} {...place.props} />
    </form>
  );
}

/** Only a product without purchases can go; the server says so otherwise. */
export function useRemoveProduct() {
  return useLedgerChange(({ id }: { id: string; name: string }, key) => take(api.DELETE("/api/v1/sealed/products/{product_id}", { params: { path: { product_id: id } }, headers: key })), ({ name }) => `Deleted ${name}`);
}
