import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useId, useState } from "react";

import type { Library } from "../../data/library";
import { collectionName, collectionsQuery } from "../../data/openCollection";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { AmountField, DateField, Select, Switch, TextField } from "../../ui/Field";
import { Fold } from "../../ui/Fold";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Note } from "../../ui/Note";
import { fieldsReady, useField } from "../../ui/useField";
import { useAmount, useDay } from "../../ui/useReadField";
import { type Draft, type DraftChange, useDraftChange, useNewCollection } from "./data";
import { amountOf, centsOf, isOrder, some } from "./words";

type Props = { draft: Draft; library: Library | undefined };
type Mode = Draft["options"]["mode"];
const NEW = "\nnew";
const NONE = "\nnone";
const RATE = /^\d{1,6}([.,]\d{1,8})?$/;
const RATE_HINT = "Enter a rate, for example 0.92";
export const SIGNS: Record<string, string> = { EUR: "€", USD: "$", GBP: "£", JPY: "¥" };

/** Every storage that can be chosen: those of the collection, and those the import would create. */
export const storageNames = (draft: Draft, library: Library | undefined): string[] =>
  [...new Set([...(library?.storages.map(({ name }) => name) ?? []), ...draft.new_storages])];

/** The collection, and what is done with the rows. Each choice shows its result at once. */
export function Target({ draft }: Props) {
  const { data: files = [] } = useQuery(collectionsQuery);
  const [creating, setCreating] = useState(false);
  const change = useDraftChange(draft.id);
  const { collection, mode } = draft.options;
  const set = (options: NonNullable<DraftChange["options"]>) => change.run({ draft: { options } });
  return (
    <div className="import-form">
      <div className="import-pair">
        <Select
          label="Save to" value={collection ?? ""} aria-busy={change.busy || undefined}
          onChange={({ target }) => (target.value === NEW ? setCreating(true) : set({ collection: target.value }))}
        >
          {collection === null && <option value="" disabled>Choose the collection</option>}
          {[...new Set([...files, ...(collection ? [collection] : [])])].map((file) => <option key={file} value={file}>{collectionName(file)}</option>)}
          <option value={NEW}>New collection</option>
        </Select>
        {!isOrder(draft) && (
          <Select label="What to do" value={mode} onChange={({ target }) => set({ mode: target.value as Mode, ...(target.value !== "add" && { record_purchase: false, arrived: true }) })}>
            <option value="add">Add to it</option>
            <option value="replace">Replace everything</option>
            <option value="subtract">Take away</option>
            <option value="prices_only">Only prices and dates</option>
          </Select>
        )}
      </div>
      <NotSavedNote change={change} />
      <NewCollection open={creating} onClose={() => setCreating(false)} onCreated={(file) => {
        setCreating(false);
        set({ collection: file });
      }} />
    </div>
  );
}

/** The cards of an order are new, or somebody has added them already and only the order was missing. */
export function OrderKind({ draft }: { draft: Draft }) {
  const change = useDraftChange(draft.id);
  return (
    <div className="import-form">
      <Select label="The cards of this order" value={draft.options.mode} aria-busy={change.busy || undefined} onChange={({ target }) => change.run({ draft: { options: { mode: target.value as Mode, ...(target.value !== "add" && { arrived: true }) } } })}>
        <option value="add">Add them</option>
        <option value="prices_only">Only prices and dates</option>
      </Select>
      <NotSavedNote change={change} />
    </div>
  );
}

/** Which currency, and what it is worth. Without that, prices would be lost, so it is asked before saving. */
export function MoneyQuestions({ draft }: { draft: Draft }) {
  const { order, saves, options } = draft;
  const lost = Object.entries(saves.lost_prices);
  if (draft.state !== "ready" || (!order.unclear.includes("currency") && lost.length === 0)) return null;
  if (order.unclear.includes("currency")) return <Note kind="warn">Some prices have no currency sign.<CurrencyChoice draft={draft} ask /></Note>;
  return (
    <Note kind="warn">
      {lost.map(([currency, count]) => `${some(count, "price")} in ${currency}`).join(", ")}{options.without_prices ? ": will stay empty." : ". What was it worth?"}
      <Rates key={lost.map(([currency]) => currency).join()} draft={draft} currencies={lost.map(([currency]) => currency)} />
    </Note>
  );
}

function CurrencyChoice({ draft, ask = false }: { draft: Draft; ask?: boolean }) {
  const change = useDraftChange(draft.id);
  const { currency } = draft.order;
  return (
    <div className="import-form">
      <Select label="Prices without a sign are in" value={ask ? "" : currency} aria-busy={change.busy || undefined} onChange={({ target }) => change.run({ draft: { order: { currency: target.value } } })}>
        {ask && <option value="" disabled>Choose the currency</option>}
        {[...new Set([...CURRENCIES, currency])].map((one) => <option key={one}>{one}</option>)}
      </Select>
      <NotSavedNote change={change} />
    </div>
  );
}

function Rates({ draft, currencies }: { draft: Draft; currencies: readonly string[] }) {
  const change = useDraftChange(draft.id);
  const [texts, setTexts] = useState<Record<string, string>>({});
  const [tried, setTried] = useState(false);
  const bad = (currency: string) => (RATE.test((texts[currency] ?? "").trim()) ? undefined : RATE_HINT);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setTried(true);
    if (currencies.some(bad)) return;
    change.run({ draft: { order: { rates: Object.fromEntries(currencies.map((currency) => [currency, texts[currency]!.trim().replace(",", ".")])) } } });
  };
  return (
    <form className="import-form" onSubmit={submit} noValidate>
      {currencies.map((currency) => (
        <TextField key={currency} label={`Euro for 1 ${currency}`} inputMode="decimal" autoComplete="off" value={texts[currency] ?? ""} error={tried ? bad(currency) : undefined} onChange={({ target }) => setTexts({ ...texts, [currency]: target.value })} />
      ))}
      <NotSavedNote change={change} />
      <div className="import-buttons">
        <Button small type="submit" busy={change.busy}>Use this rate</Button>
        {!draft.options.without_prices && <Button small look="quiet" disabled={change.busy} onClick={() => change.run({ draft: { options: { without_prices: true } } })}>Leave empty</Button>}
      </div>
    </form>
  );
}

function NewCollection({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (file: string) => void }) {
  const form = useId();
  const create = useNewCollection(onCreated);
  return (
    <Dialog open={open} onClose={onClose} title="New collection" actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={create.busy}>Create</Button></>}>
      <NameForm id={form} create={create} />
    </Dialog>
  );
}

function NameForm({ id, create }: { id: string; create: ReturnType<typeof useNewCollection> }) {
  const name = useField("", (text) => (text.trim() ? undefined : "Enter a name"));
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (fieldsReady(event.currentTarget, [name])) create.run({ name: name.value.trim() });
  };
  return (
    <form id={id} className="import-form" onSubmit={submit} noValidate>
      <TextField label="Name" autoComplete="off" {...name.props} />
      <NotSavedNote change={create} />
    </form>
  );
}

/** Storage, purchase and prices. Needed now and then, so folded away for a file. */
export function SaveTo({ draft, library }: Props) {
  const change = useDraftChange(draft.id);
  const [mapping, setMapping] = useState(false);
  const { options, new_storages: created } = draft;
  const named = [...new Set([...created, ...Object.keys(options.storage_map ?? {})])];
  const adds = options.mode === "add" || options.mode === "replace";
  const content = (
    <div className="import-form">
      {adds && (
        <Select label="Storage for rows that name none" value={options.default_storage ?? ""} onChange={({ target }) => change.run({ draft: { options: { default_storage: target.value || null } } })}>
          <option value="">No storage</option>
          {[...new Set([...storageNames(draft, library), ...(options.default_storage ? [options.default_storage] : [])])].map((name) => <option key={name} value={name}>{name}</option>)}
        </Select>
      )}
      {adds && named.length > 0 && (
        <div className="import-line"><span>{some(named.length, "storage")} from the file<small>{created.length > 0 ? `${some(created.length, "storage")} will be created` : "All have a place"}</small></span><Button small onClick={() => setMapping(true)}>Change</Button></div>
      )}
      {options.mode === "prices_only" && <Switch label="Also replace prices and dates that are there" checked={options.overwrite_prices} onChange={({ target }) => change.run({ draft: { options: { overwrite_prices: target.checked } } })} />}
      {(options.mode === "add" || (options.mode === "prices_only" && isOrder(draft))) && <Switch label="Record as a purchase" checked={options.record_purchase} onChange={({ target }) => change.run({ draft: { options: { record_purchase: target.checked, ...(!target.checked && { arrived: true }) } } })} />}
      {options.record_purchase && options.mode === "add" && <Switch label="The parcel has arrived" checked={options.arrived} onChange={({ target }) => change.run({ draft: { options: { arrived: target.checked } } })} />}
      <NotSavedNote change={change} />
      {draft.csv && options.mode !== "subtract" && !options.record_purchase && !draft.order.unclear.includes("currency") && <CurrencyChoice draft={draft} />}
      {options.record_purchase && !isOrder(draft) && <OrderDetails key={orderKey(draft)} draft={draft} />}
      <Storages draft={draft} library={library} names={named} open={mapping} onClose={() => setMapping(false)} />
    </div>
  );
  if (isOrder(draft)) return content;
  return <Fold title={<>More options<small>{adds ? "Storage, purchase, currency" : options.mode === "prices_only" ? "Prices and dates" : "None for this"}</small></>} open={options.record_purchase || created.length > 0}>{content}</Fold>;
}

/** For each storage the file names and the collection lacks: create it, use another one, or none. */
function Storages({ draft, library, names, open, onClose }: Props & { names: readonly string[]; open: boolean; onClose: () => void }) {
  const form = useId();
  const change = useDraftChange(draft.id, onClose);
  return (
    <Dialog open={open} onClose={onClose} title="Storages of the file" actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={change.busy}>Use these</Button></>}>
      <StoragesForm id={form} draft={draft} library={library} names={names} change={change} />
    </Dialog>
  );
}

function StoragesForm({ id, draft, library, names, change }: Props & { id: string; names: readonly string[]; change: ReturnType<typeof useDraftChange> }) {
  const map = draft.options.storage_map ?? {};
  const [chosen, setChosen] = useState<Record<string, string>>(() => Object.fromEntries(names.map((name) => [name, name in map ? (map[name] ?? NONE) : name])));
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const storage_map = Object.fromEntries(Object.entries(chosen).map(([name, target]) => [name, target === NONE ? null : target]));
    change.run({ draft: { options: { missing_storages: "map", storage_map } } });
  };
  return (
    <form id={id} className="import-form" onSubmit={submit}>
      {names.map((name) => (
        <Select key={name} label={name} value={chosen[name]} onChange={({ target }) => setChosen({ ...chosen, [name]: target.value })}>
          <option value={name}>Create it</option>
          {library?.storages.filter((storage) => storage.name !== name).map((storage) => <option key={storage.name} value={storage.name}>Use {storage.name}</option>)}
          <option value={NONE}>No storage</option>
        </Select>
      ))}
      <NotSavedNote change={change} />
    </form>
  );
}

const CURRENCIES = ["EUR", "USD", "GBP", "CHF", "JPY", "PLN", "CZK", "SEK", "DKK", "NOK", "CAD", "AUD"];

/** What is typed stays while rows are corrected; it starts anew when the details themselves changed. */
export const orderKey = ({ order }: Draft): string => JSON.stringify([order.seller, order.reference, order.date, order.currency, order.fx_rate, order.shipping, order.fees, order.unclear]);

/** Belongs to the purchase, not to the cards. */
export function OrderDetails({ draft }: { draft: Draft }) {
  const { order } = draft;
  // What the document does not say for certain has to be entered. It starts empty, with no figure to be waved through.
  const unclear = (name: "shipping" | "fees") => order.unclear.includes(name);
  const amountStart = (name: "shipping" | "fees") => ({ strict: true, ...(unclear(name) ? {} : { optional: true, start: centsOf(order[name]) }) });
  const [seller, setSeller] = useState(order.seller);
  const [reference, setReference] = useState(order.reference ?? "");
  const [currency, setCurrency] = useState(order.currency);
  const sign = SIGNS[currency] ?? currency;
  const date = useDay({ past: true, optional: true, start: order.date ?? undefined });
  const shipping = useAmount({ currency: sign, ...amountStart("shipping") });
  const fees = useAmount({ currency: sign, ...amountStart("fees") });
  const rate = useField(order.fx_rate ?? "", (text) => (text.trim() === "" || RATE.test(text.trim()) ? undefined : RATE_HINT));
  const change = useDraftChange(draft.id);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [date, shipping, fees, rate])) return;
    change.run({ draft: { order: {
      seller: seller.trim(), reference: reference.trim() || null, date: date.value, currency, shipping: amountOf(shipping.value) ?? "0", fees: amountOf(fees.value) ?? "0",
      ...(currency !== "EUR" && { fx_rate: rate.value.trim().replace(",", ".") || null }),
    } } });
  };
  return (
    <form className="import-form" onSubmit={submit} noValidate>
      <TextField label="Seller" autoComplete="off" value={seller} onChange={({ target }) => setSeller(target.value)} />
      <div className="import-pair">
        <TextField label="Order number" autoComplete="off" value={reference} onChange={({ target }) => setReference(target.value)} />
        <DateField label="Date" {...date.props} />
      </div>
      <div className="import-pair">
        <AmountField label="Postage" hint={unclear("shipping") ? "Not certain in the document" : undefined} {...shipping.props} />
        <AmountField label="Fees" hint={unclear("fees") ? "Not certain in the document" : undefined} {...fees.props} />
      </div>
      <div className="import-pair">
        <Select label="Currency" value={currency} onChange={({ target }) => setCurrency(target.value)}>{[...new Set([...CURRENCIES, order.currency])].map((one) => <option key={one}>{one}</option>)}</Select>
        {currency !== "EUR" && <TextField label={`Euro for 1 ${currency}`} inputMode="decimal" autoComplete="off" {...rate.props} />}
      </div>
      <NotSavedNote change={change} />
      <div><Button type="submit" busy={change.busy}>Keep these details</Button></div>
    </form>
  );
}
