import { useQueries, useQuery } from "@tanstack/react-query";
import { type FormEvent, type ReactNode, useEffect, useId, useRef, useState } from "react";

import { checkRate, rateOf, rateText, signOf } from "../../data/currency";
import { useFormStart } from "../../data/formStart";
import type { Library } from "../../data/library";
import { longDate } from "../../data/money";
import { collectionName, collectionsQuery } from "../../data/openCollection";
import { plain } from "../../data/reading";
import { rateQuery } from "../../data/rates";
import { Button } from "../../ui/Button";
import { ChangedMeanwhile } from "../../ui/ChangedMeanwhile";
import { CurrencySelect, RateField } from "../../ui/CurrencyField";
import { Dialog } from "../../ui/Dialog";
import { AmountField, DateField, RadioList, Select, Switch, TextField } from "../../ui/Field";
import { Fold } from "../../ui/Fold";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Note } from "../../ui/Note";
import { fieldsReady, useField } from "../../ui/useField";
import { useAmount, useDay } from "../../ui/useReadField";
import { isListed, useRate } from "../../ui/useRate";
import { type Draft, type DraftChange, useDraftChange, useNewCollection } from "./data";
import { amountOf, centsOf, isOrder, some, typedAmount } from "./words";

type Props = { draft: Draft; library: Library | undefined };
type Mode = Draft["options"]["mode"];
type Choices = Partial<NonNullable<DraftChange["options"]>>;
const NEW = "\nnew";
const NONE = "\nnone";

/** Every storage that can be chosen: those of the collection, and those the import would create. */
export const storageNames = (draft: Draft, library: Library | undefined): string[] =>
  [...new Set([...(library?.storages.map(({ name }) => name) ?? []), ...draft.new_storages])];

/** Choices that are made while the one before is on its way wait for it. The page shows them at once, and shows what is kept if they fail. */
function useOptions(draft: Draft) {
  const [chosen, setChosen] = useState<Choices>({});
  const waiting = useRef<Choices>(undefined);
  const change = useDraftChange(draft.id, () => waiting.current === undefined && setChosen({}), () => {
    waiting.current = undefined;
    setChosen({});
  });
  const { busy, run } = change;
  useEffect(() => {
    if (busy || waiting.current === undefined) return;
    const options = waiting.current;
    waiting.current = undefined;
    run({ draft: { options } });
  }, [busy, run]);
  const sending = useRef(false);
  useEffect(() => {
    sending.current = busy;
  }, [busy]);
  const set = (options: Choices) => {
    setChosen((old) => ({ ...old, ...options }));
    if (sending.current) waiting.current = { ...waiting.current, ...options };
    else {
      sending.current = true;
      run({ draft: { options } });
    }
  };
  return { change, set, options: { ...draft.options, ...chosen } as Draft["options"] };
}

/** Where it is saved to. null: nobody said, or it is gone and has to be chosen anew. */
export function useTargetOf(collection: string | null | undefined): string | null {
  const { data: files } = useQuery(collectionsQuery);
  return collection && (!files || files.includes(collection)) ? collection : null;
}

/** The collection, and what is done with the rows. Each choice shows its result at once. */
export function Target({ draft }: Props) {
  const { data: files = [] } = useQuery(collectionsQuery);
  const [creating, setCreating] = useState(false);
  const { change, set, options: { collection: wanted, mode } } = useOptions(draft);
  const collection = useTargetOf(wanted);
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

/** The cards of an order are new, or somebody has added them already and only the order was missing. Suggested, never chosen by itself. */
export function OrderKind({ draft }: { draft: Draft }) {
  const { change, set, options } = useOptions(draft);
  const { copies: all, found, unpriced, replaces, unclear } = draft.present;
  const isThere = options.mode === "prices_only";
  return (
    <div className="import-form import-kind">
      <RadioList
        label="The cards of this order" value={options.mode} onChange={(mode) => set({ mode, ...(mode !== "add" && { arrived: true }), ...(draft.order.known_again && { again: mode === "add" }) })}
        options={[{ value: "add", label: draft.order.known_again ? "Add these cards a second time" : "Add these cards" }, { value: "prices_only", label: <>They are already in my collection<small>Fills in prices and dates. Adds only what you choose below.</small></> }] satisfies { value: Mode; label: ReactNode }[]}
      />
      {!isThere && unpriced > 0 && unpriced * 2 >= all && <Note>{unpriced === all ? (all === 1 ? "This card is" : `All ${all} cards are`) : `${unpriced} of ${all} cards are`} in your collection already, without a price.</Note>}
      {isThere && (found > unpriced || options.overwrite_prices) && (
        <div>
          <Switch label={options.record_purchase && replaces > 0 ? `Also replace the price of ${some(replaces, "card")} that ${replaces === 1 ? "has" : "have"} one` : "Also replace prices that are there"} checked={options.overwrite_prices} onChange={({ target }) => set({ overwrite_prices: target.checked })} />
          {options.overwrite_prices && options.record_purchase && unclear > 0 && <p className="small">Of {some(unclear, "row")} it is not clear which cards are meant. Choose the place there, or their prices stay.</p>}
        </div>
      )}
      <NotSavedNote change={change} />
    </div>
  );
}

/** Whether the parcel is there; if not, the cards wait. */
export function OrderArrival({ draft }: { draft: Draft }) {
  const { change, set, options } = useOptions(draft);
  if (!options.record_purchase || options.mode !== "add") return null;
  return (
    <div className="import-form">
      <div>
        <Switch label="The parcel has arrived" checked={options.arrived} onChange={({ target }) => set({ arrived: target.checked })} />
        {!options.arrived && <p className="small">The cards wait until you mark the parcel as arrived, under Money, Purchases.</p>}
      </div>
      <NotSavedNote change={change} />
    </div>
  );
}

/** The number of the order, always in view: by it the same order is known again. */
export function OrderNumber({ draft }: { draft: Draft }) {
  const [asks, setAsks] = useState(false);
  const form = useId();
  const change = useDraftChange(draft.id, () => setAsks(false));
  const { reference } = draft.order;
  return (
    <>
      <div className="import-line"><span>Order number<small>{reference ?? "Not known"}</small></span>{draft.state === "ready" && <Button small aria-label={reference ? "Change the order number" : "Enter the order number"} onClick={() => setAsks(true)}>{reference ? "Change" : "Enter"}</Button>}</div>
      <Dialog open={asks} onClose={() => setAsks(false)} title="Order number" actions={<><Button onClick={() => setAsks(false)}>Cancel</Button><Button look="main" type="submit" form={form} busy={change.busy}>Keep</Button></>}>
        <NumberForm id={form} draft={draft} change={change} />
      </Dialog>
    </>
  );
}

function NumberForm({ id, draft, change }: { id: string; draft: Draft; change: ReturnType<typeof useDraftChange> }) {
  const [text, setText] = useState(draft.order.reference ?? "");
  const [seen] = useState(draft.revision);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    change.run({ draft: { order: { reference: text.trim() || null } }, revision: change.problem?.conflict ? draft.revision : seen });
  };
  return (
    <form id={id} className="import-form" onSubmit={submit} noValidate>
      <TextField label="Order number" autoComplete="off" value={text} onChange={({ target }) => setText(target.value)} />
      <NotSavedNote change={change} />
    </form>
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
      <Rates isMissing draft={draft} currencies={lost.map(([currency]) => currency)} />
    </Note>
  );
}

function CurrencyChoice({ draft, ask = false }: { draft: Draft; ask?: boolean }) {
  const change = useDraftChange(draft.id);
  return (
    <div className="import-form">
      <CurrencySelect label="Prices without a sign are in" value={ask ? null : draft.order.currency} busy={change.busy} onChange={(currency) => change.run({ draft: { order: { currency } } })} />
      <NotSavedNote change={change} />
    </div>
  );
}

/** `isMissing`: asked because prices have no rate. It counts for these only, and they can stay empty. Otherwise it is for all prices. */
export function Rates({ draft, currencies, isMissing = false }: { draft: Draft; currencies: readonly string[]; isMissing?: boolean }) {
  const change = useDraftChange(draft.id);
  const [texts, setTexts] = useState<Record<string, string>>({});
  const [tried, setTried] = useState(false);
  // The server fills in what it knows. What is asked here may have become known since.
  const known = useQueries({ queries: currencies.map((currency) => rateQuery(currency, draft.order.date ?? "")) });
  const bad = (currency: string) => checkRate(texts[currency] ?? "");
  const hasOthers = (currency: string) => draft.saves.rates.some((use) => use.currency === currency);
  const hint = (currency: string) => (!isMissing ? `Replaces the rate of the day for all prices in ${currency}` : hasOthers(currency) ? "Only for the prices without a rate. The others keep the rate of their day." : undefined);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, currencies.map((currency) => ({ problem: bad(currency), show: () => setTried(true) })))) return;
    const rates = Object.fromEntries(currencies.map((currency) => [currency, rateOf(texts[currency]!)]));
    change.run({ draft: { order: isMissing ? { missing_rates: rates } : { rates } } });
  };
  return (
    <form className="import-form" onSubmit={submit} noValidate>
      {currencies.map((currency, at) => (
        <RateField key={currency} currency={currency} hint={hint(currency)} amount={null} known={known[at]?.data?.rate} onUse={() => setTexts({ ...texts, [currency]: known[at]?.data?.rate?.per_eur ?? "" })} value={texts[currency] ?? ""} error={tried ? bad(currency) : undefined} onChange={({ target }) => setTexts({ ...texts, [currency]: target.value })} />
      ))}
      <NotSavedNote change={change} />
      <div className="import-buttons">
        <Button small type="submit" busy={change.busy}>Use this rate</Button>
        {isMissing && !draft.options.without_prices && <Button small look="quiet" disabled={change.busy} onClick={() => change.run({ draft: { options: { without_prices: true } } })}>Leave empty</Button>}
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
  const { change, set, options } = useOptions(draft);
  const [mapping, setMapping] = useState(false);
  const { new_storages: created } = draft;
  const named = [...new Set([...created, ...Object.keys(options.storage_map ?? {})])];
  const adds = options.mode === "add" || options.mode === "replace";
  const content = (
    <div className="import-form">
      {adds && (
        <Select label="Storage for rows that name none" value={options.default_storage ?? ""} onChange={({ target }) => set({ default_storage: target.value || null })}>
          <option value="">No storage</option>
          {[...new Set([...storageNames(draft, library), ...(options.default_storage ? [options.default_storage] : [])])].map((name) => <option key={name} value={name}>{name}</option>)}
        </Select>
      )}
      {adds && named.length > 0 && (
        <div className="import-line"><span>{some(named.length, "storage")} from the file<small>{created.length > 0 ? `${some(created.length, "storage")} will be created` : "All have a place"}</small></span><Button small onClick={() => setMapping(true)}>Change</Button></div>
      )}
      {options.mode === "prices_only" && !isOrder(draft) && <Switch label="Also replace prices and dates that are there" checked={options.overwrite_prices} onChange={({ target }) => set({ overwrite_prices: target.checked })} />}
      {(options.mode === "add" || (options.mode === "prices_only" && isOrder(draft))) && <Switch label="Record as a purchase" checked={options.record_purchase} onChange={({ target }) => set({ record_purchase: target.checked, ...(!target.checked && { arrived: true }) })} />}
      {options.record_purchase && options.mode === "add" && !isOrder(draft) && <Switch label="The parcel has arrived" checked={options.arrived} onChange={({ target }) => set({ arrived: target.checked })} />}
      <NotSavedNote change={change} />
      {draft.csv && options.mode !== "subtract" && !options.record_purchase && !draft.order.unclear.includes("currency") && <CurrencyChoice draft={draft} />}
      {options.record_purchase && !isOrder(draft) && <><OrderNumber draft={draft} /><OrderDetails draft={draft} /></>}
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

const targetWords = (name: string, target: string) => (target === NONE ? "No storage" : target === name ? "Create it" : `Use ${target}`);

function StoragesForm({ id, draft, library, names: known, change }: Props & { id: string; names: readonly string[]; change: ReturnType<typeof useDraftChange> }) {
  const [first] = useState(known);
  const names = [...new Set([...first, ...known])]; // one that another device left out of its choice stays to be chosen here
  const map = draft.options.storage_map ?? {};
  const now: Record<string, string> = Object.fromEntries(names.map((name) => [name, name in map ? (map[name] ?? NONE) : name]));
  const [chosen, setChosen] = useState(now);
  const form = useFormStart(now, chosen, (put) => setChosen((all) => ({ ...all, ...(put as Record<string, string>) })));
  // The map is kept as a whole. It starts from the one of this revision, so it holds what another device chose.
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (change.problem?.saved === "unknown") return change.again(); // first it has to be known
    if (!form.isClear()) return;
    const storage_map = Object.fromEntries(names.map((name) => [name, chosen[name] === NONE ? null : chosen[name]!]));
    change.run({ draft: { options: { missing_storages: "map", storage_map } }, revision: draft.revision });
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
      <ChangedMeanwhile form={form} fields={Object.fromEntries(names.map((name) => [name, [name, (target: string) => targetWords(name, target)] as const]))} />
      <NotSavedNote change={change} />
    </form>
  );
}

/** Belongs to the purchase, not to the cards. What is typed stays, whatever changes meanwhile. */
export function OrderDetails({ draft }: { draft: Draft }) {
  const { order } = draft;
  // What the document does not say for certain has to be entered. It starts empty, with no figure to be waved through.
  const unclear = (name: "shipping" | "fees") => order.unclear.includes(name);
  const amountStart = (name: "shipping" | "fees") => ({ strict: true, ...(unclear(name) ? {} : { optional: true, start: centsOf(order[name]) }) });
  const [seller, setSeller] = useState(order.seller);
  const [currency, setCurrency] = useState(order.currency);
  const sign = signOf(currency);
  const date = useDay({ past: true, optional: true, start: order.date ?? undefined });
  const shipping = useAmount({ currency: sign, ...amountStart("shipping") });
  const fees = useAmount({ currency: sign, ...amountStart("fees") });
  const rate = useRate({ currency, date: date.value, stored: { currency: order.currency, date: order.date, rate: order.fx_rate, source: order.fx_source, day: order.fx_day } });
  const total = Number(order.stated_total ?? order.stated_articles ?? 0);
  const change = useDraftChange(draft.id);
  const cost = (name: "shipping" | "fees") => (unclear(name) ? "" : plain(centsOf(order[name])!));
  const form = useFormStart(
    { seller: order.seller, currency: order.currency, date: order.date ?? "", shipping: cost("shipping"), fees: cost("fees"), rate: isListed(order.fx_source) ? "" : rateText(order.fx_rate) },
    { seller: seller.trim(), currency, date: date.value ?? date.text.trim(), shipping: typedAmount(shipping), fees: typedAmount(fees), rate: rate.entered },
    (put) => {
      if (put.seller !== undefined) setSeller(put.seller);
      if (put.currency !== undefined) setCurrency(put.currency);
      if (put.date !== undefined) date.set(put.date && longDate(put.date));
      if (put.shipping !== undefined) shipping.set(put.shipping);
      if (put.fees !== undefined) fees.set(put.fees);
      if (put.rate !== undefined) rate.enter(put.rate);
    },
  );
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (change.problem?.saved === "unknown") return change.again(); // first it has to be known
    if (!form.isClear()) return;
    if (!fieldsReady(event.currentTarget, [date, shipping, fees, rate])) return;
    change.run({ draft: { order: {
      seller: seller.trim(), date: date.value, currency, shipping: amountOf(shipping.value) ?? "0", fees: amountOf(fees.value) ?? "0",
      ...(currency !== "EUR" && rate.sent),
    } }, revision: draft.revision });
  };
  return (
    <form className="import-form" onSubmit={submit} noValidate>
      <div className="import-pair">
        <TextField label="Seller" autoComplete="off" value={seller} onChange={({ target }) => setSeller(target.value)} />
        <DateField label="Date" {...date.props} />
      </div>
      <div className="import-pair">
        <AmountField label="Postage" hint={unclear("shipping") ? "Not certain in the document" : undefined} {...shipping.props} />
        <AmountField label="Fees" hint={unclear("fees") ? "Not certain in the document" : undefined} {...fees.props} />
      </div>
      <div className="import-pair">
        <CurrencySelect value={currency} onChange={setCurrency} />
        {currency !== "EUR" && <RateField currency={currency} amount={currency === order.currency && total > 0 ? total : null} {...rate.props} />}
      </div>
      <ChangedMeanwhile
        form={form}
        fields={{
          seller: ["Seller"], currency: ["Currency"], date: ["Date", (value) => (/^\d{4}-/.test(value) ? longDate(value) : value)],
          shipping: ["Postage"], fees: ["Fees"], rate: ["Rate"],
        }}
      />
      <NotSavedNote change={change} />
      <div><Button type="submit" busy={change.busy}>Keep these details</Button></div>
    </form>
  );
}
