import { type FormEvent, type ReactNode, useId, useRef, useState } from "react";

import { ApiError } from "../../api/errors";
import { signOf } from "../../data/currency";
import { collectionName, useFormCollection } from "../../data/openCollection";
import { useOpenLibrary } from "../../data/openLibrary";
import { money, today } from "../../data/money";
import { Button, ButtonLink } from "../../ui/Button";
import { CurrencySelect, RateField } from "../../ui/CurrencyField";
import { Dialog } from "../../ui/Dialog";
import { AmountField, CheckBox, DateField, Select, TextArea, TextField } from "../../ui/Field";
import { Fold } from "../../ui/Fold";
import { Link } from "../../ui/Link";
import { List, Row, Thumb } from "../../ui/Row";
import { Segmented } from "../../ui/Segmented";
import { useRate } from "../../ui/useRate";
import { fieldsReady, useField } from "../../ui/useField";
import { useAmount, useDay } from "../../ui/useReadField";
import { useCloseAfterSave, useTellBusy } from "../../ui/useTellBusy";
import { type EntryDetail, type EntryInput, useCorrect, useRecord } from "./data";
import { Decision } from "./Decision";
import { type EntryType, differences, type FormLine, inputOf, linesOf, momentsOf, newLine, standsForPaid, totalOf } from "./formLines";
import { type EditorHandle, LineEditor } from "./LineEditor";
import { MoneyNotSaved } from "./MoneyNotSaved";
import { useEntryPicture } from "./useEntryPicture";
import { centsOf, copies, costsOf, extrasOf, lineWords, platformName, some, textOf } from "./words";

const TYPES: { value: EntryType; label: string }[] = [{ value: "buy", label: "Bought" }, { value: "sell", label: "Sold" }, { value: "expense", label: "Expense" }];
const SAVE: Record<EntryType, string> = { buy: "Save purchase", sell: "Save sale", expense: "Save expense", adjust: "Save" };
const PLACES = ["Cardmarket", "eBay", "TCGplayer", "Shop"];
const OTHER = "\nother";
const FIRST = 4;

interface Props {
  open: boolean;
  onClose: () => void;
  /** The entry that is changed; without it a new one is written. */
  entry?: EntryDetail;
  platforms?: readonly string[];
  /** A new sale begins with it. */
  sells?: FormLine["item"];
}

/** One form for everything that costs or brings in money. */
export function EntryForm({ open, onClose, entry, platforms = [], sells = null }: Props) {
  const form = useId();
  const [type, setType] = useState<EntryType>(entry?.type ?? (sells ? "sell" : "buy"));
  const [busy, setBusy] = useState(false);
  const [time, setTime] = useState(0);
  const title = !entry ? "Add entry" : entry.type === "buy" ? "Edit order" : entry.type === "sell" ? "Edit sale" : entry.type === "expense" ? "Edit expense" : "Edit entry";
  return (
    <Dialog
      open={open} onClose={onClose} title={title}
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={busy}>{entry ? "Save" : SAVE[type]}</Button></>}
    >
      {!entry && <Segmented label="Kind of entry" value={type} options={TYPES} onChange={setType} />}
      <Fields key={entry ? `edit ${time}` : type} id={form} type={type} now={entry} onAgain={() => setTime(time + 1)} platforms={platforms} sells={type === "sell" ? sells : null} onBusy={setBusy} onClose={onClose} />
    </Dialog>
  );
}

const cents = (text: string | undefined) => (text === undefined ? undefined : centsOf(text) || undefined);

/** `now` follows what other devices do. The fields, and what they are compared with, belong to the moment the form was opened. */
function Fields({ id, type, now, platforms, sells, onBusy, onClose, onAgain }: { id: string; type: EntryType; now: EntryDetail | undefined; onAgain: () => void; platforms: readonly string[]; sells: FormLine["item"]; onBusy: (busy: boolean) => void; onClose: () => void }) {
  const [entry] = useState(now);
  const { library } = useOpenLibrary();
  const { file, isGone } = useFormCollection();
  const from = isGone ? null : (file ?? null);
  const [without, setWithout] = useState(false); // it is gone, and the sale is recorded without taking cards out
  const [stopped, setStopped] = useState(0);
  const [lines, setLines] = useState<FormLine[]>(() => (entry ? linesOf(entry) : [{ ...newLine(), item: sells }]));
  const [editing, setEditing] = useState<string | null>(entry && entry.line_list.length > 0 ? null : (lines[0]?.key ?? null));
  const [typing, setTyping] = useState<number | null>(null);
  const [all, setAll] = useState(false);
  const hadNone = entry?.line_list.length === 0; // an old order; it may stay so
  const editor = useRef<EditorHandle>(null);
  const form = useRef<HTMLFormElement>(null);
  const places = [...new Set([...PLACES, ...platforms.map(platformName), ...(entry?.platform ? [platformName(entry.platform)] : [])])];
  const [place, setPlace] = useState(entry ? platformName(entry.platform) : "Cardmarket");
  const other = useField("", (text) => (text.trim() ? undefined : "Enter where"));
  const [who, setWho] = useState(entry?.counterparty ?? "");
  const [reference, setReference] = useState(entry?.reference ?? "");
  const [note, setNote] = useState(entry?.note ?? "");
  const [currency, setCurrency] = useState(entry?.currency ?? "EUR");
  const [waits, setWaits] = useState(false);
  const isForeign = currency !== "EUR";
  const sign = signOf(currency);
  const day = useDay({ past: true, start: entry ? (entry.date ?? undefined) : today() });
  const received = useDay({ past: true, optional: true, start: entry?.received_on ?? undefined, check: (one) => (day.value && one < day.value ? "This is before the order" : undefined) });
  // The day of an entry is the one of the payment if a document names both. The other one is a field of its own then.
  const moments = entry?.type === "buy" ? entry.moments : null;
  const isPaidDay = moments !== null && standsForPaid(moments, entry?.date);
  const beside = useDay({ past: true, optional: true, start: (isPaidDay ? moments.ordered : moments?.paid)?.slice(0, 10) });
  const orderedOn = isPaidDay ? beside.value : day.value;
  const sentOn = useDay({ past: true, optional: true, start: moments?.sent?.slice(0, 10), check: (one) => (orderedOn && one < orderedOn ? "This is before the order" : undefined) });
  const [tracking, setTracking] = useState(moments?.tracking ?? "");
  const rate = useRate({ currency, date: day.value, stored: entry && { currency: entry.currency, date: entry.date, rate: entry.fx_rate, source: entry.fx_source, day: entry.fx_day } });
  const before = costsOf(entry?.extras ?? []);
  const options = (start: number) => ({ currency: sign, strict: true, optional: true, start: start || undefined });
  const postage = useAmount(options(before.postage));
  const fees = useAmount(options(before.fees));
  const got = useAmount(options(before.received));
  const discount = useAmount(options(before.discount));
  const more = useAmount(options(before.other));
  const stated = useAmount({ ...options(0), start: cents(entry?.stated_total ?? undefined) });

  const close = useCloseAfterSave(onClose);
  const record = useRecord(close);
  const correct = useCorrect(entry?.id ?? "", close);
  const change = entry ? correct : record;
  const [sent, setSent] = useState<EntryInput>();
  const { busy } = change;
  useTellBusy(busy, onBusy);

  const isBuy = type === "buy";
  const isSale = type === "sell";
  const isLost = isSale && !entry && isGone && !without;
  const costs = { postage: postage.value ?? 0, received: got.value ?? 0, fees: fees.value ?? 0, other: more.value ?? 0, discount: discount.value ?? 0 };
  const items = totalOf(lines);
  const extra = isSale ? costs.received - costs.postage - costs.fees - costs.other - costs.discount : costs.postage + costs.fees + costs.other - costs.discount;
  const total = items === null ? null : items + extra;
  /** What is known of it now, with the amount that is being typed: to show what the exchange rate makes of it. */
  const worth = stated.value ?? lines.reduce((sum, line) => sum + ((line.key === editing ? typing : line.cents) ?? 0), extra);

  /** What it was in euro until now, if another rate changes that. */
  const was = entry?.total_eur && rate.counts !== entry.fx_rate ? Math.abs(Number(entry.total_eur)) : undefined;

  const commit = (): FormLine[] | undefined => {
    if (editing === null) return lines;
    const line = editor.current?.line();
    return line && lines.map((one) => (one.key === editing ? line : one));
  };
  /** Checks and keeps the line that is open, then goes on with `next`. */
  const keepThen = (next: (kept: FormLine[]) => void) => {
    if (editing !== null && (!form.current || !editor.current || !fieldsReady(form.current, editor.current.fields))) return;
    const kept = commit();
    if (kept) next(kept);
  };
  const open = (key: string | null) => keepThen((kept) => {
    setLines(kept);
    setEditing(key);
  });
  /** `over`: the entry as it is now, which somebody has seen and wants to replace. */
  const save = (element: HTMLFormElement, again: boolean, over?: EntryDetail) => {
    const own = [day, ...(place === OTHER ? [other] : []), ...(isForeign ? [rate] : []), ...(type === "adjust" ? [] : [postage, fees, got, discount, more]), ...(isBuy ? [stated, received] : []), ...(moments ? [beside, sentOn] : [])];
    if (!fieldsReady(element, [...(editing !== null && editor.current ? editor.current.fields : []), ...own])) return;
    const kept = commit();
    if (!kept) return;
    const body: EntryInput = {
      type, date: day.value!, currency, ...rate.sent, platform: (place === OTHER ? other.value : place).trim(), counterparty: who.trim(), reference: reference.trim() || null, note: note.trim(),
      lines: kept.map((line) => inputOf(line, type, waits)), extras: type === "adjust" ? (entry?.extras ?? []) : extrasOf(costs, entry?.extras),
    };
    if (entry) {
      const untouched = stated.value === (cents(entry.stated_total ?? undefined) ?? null);
      const there = over && new Set(over.line_list.map((line) => line.id));
      const input: EntryInput = {
        ...body, received_on: received.value, ...(moments && momentsOf(moments, entry.date, { own: day.value!, beside: beside.value, sent: sentOn.value, received: received.value, tracking: tracking.trim() })), ...(isBuy && !untouched && { stated_total: textOf(stated.value) }),
        ...(there && { lines: body.lines.map(({ id: line, ...rest }) => (line && there.has(line) ? { id: line, ...rest } : rest)) }), // one that is gone is a new one
      };
      setSent(input);
      correct.run({ body: input, revision: (over ?? entry).revision, again });
      return;
    }
    if (isLost && kept.some(({ item }) => item?.kind === "card")) {
      setStopped(stopped + 1);
      return;
    }
    const takes = kept.flatMap((line, at) => line.takes.map(({ quantity, condition, language, first_edition, storage, position }) => ({ line: at, quantity, condition, language, first_edition, storage, position })));
    record.run({ body: { ...body, ...(from && takes.length > 0 && { apply_to: { collection: from, entries: takes } }) }, again });
  };
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    save(event.currentTarget, false);
  };
  const isOutdated = change.problem?.error instanceof ApiError && change.problem.error.code === "revision_changed";
  const duplicate = existingId(change.problem?.error);

  const shown = all || lines.length <= FIRST + 1 ? lines : lines.filter((line, at) => at < FIRST || line.key === editing);
  const about = {
    date: day.value, currency, fx_rate: rate.counts, without: entry?.transaction_id ?? null,
    costs: lines.length === 1 ? textOf(costs.postage + costs.fees + costs.other + costs.discount - costs.received) : null,
  };
  const names: ReactNode = (
    <div className="money-pair">
      {type !== "adjust" && <TextField label={isSale ? "Buyer" : "Seller"} autoComplete="off" value={who} onChange={({ target }) => setWho(target.value)} />}
      <Select label="Where" value={place} onChange={({ target }) => setPlace(target.value)}>
        <option value="">Not said</option>
        {places.map((one) => <option key={one}>{one}</option>)}
        <option value={OTHER}>Another place</option>
      </Select>
      {place === OTHER && <TextField label="Name of the place" autoComplete="off" {...other.props} />}
    </div>
  );
  return (
    <form id={id} ref={form} className="money-form" noValidate onSubmit={submit}>
      {isBuy && !entry && <p className="small">This records what you paid and adds no cards. <Link to="/add">Add cards</Link> or <Link to="/import">Import order</Link>, which does both.</p>}
      <div className="money-items">
        {shown.map((line) => (line.key === editing ? (
          <div key={line.key} className="money-editing">
            <LineEditor ref={editor} line={line} type={type} library={library} about={about} collection={entry ? null : from} isSaving={busy} isUnknown={change.problem?.saved === "unknown"} onCents={setTyping} />
            {(lines.length > 1 || hadNone) && (
              <div className="money-buttons">
                <Button look="danger" small onClick={() => { setLines(lines.filter((one) => one !== line)); setEditing(null); }}>Remove</Button>
                <Button small onClick={() => open(null)}>Done</Button>
              </div>
            )}
          </div>
        ) : <LineShown key={line.key} line={line} currency={currency} onChange={() => open(line.key)} />))}
        {shown.length < lines.length && <div className="money-flush"><Button look="quiet" small onClick={() => setAll(true)}>{some(lines.length - shown.length, "more line")}</Button></div>}
        {type !== "adjust" && (
          <div className="money-flush">
            <Button look="quiet" small onClick={() => keepThen((kept) => {
              const line = newLine();
              setLines([...kept, line]);
              setEditing(line.key);
            })}>Add another item</Button>
          </div>
        )}
      </div>
      <div className="money-pair">
        {isPaidDay && <div className="money-day"><DateField label="Ordered" {...beside.props} /></div>}
        <div className="money-day"><DateField label={isPaidDay ? "Paid on" : isBuy ? "Ordered" : isSale ? "Sold on" : "Date"} {...day.props} /></div>
        {moments && !isPaidDay && <div className="money-day"><DateField label="Paid on" {...beside.props} /></div>}
        {moments && <div className="money-day"><DateField label="Sent" {...sentOn.props} /></div>}
        {isBuy && entry && <div className="money-day"><DateField label="Received" {...received.props} /></div>}
        {type !== "adjust" && type !== "expense" && <AmountField label={isSale ? "Postage you paid" : "Postage"} {...postage.props} />}
        {type !== "adjust" && type !== "expense" && <AmountField label="Fees" {...fees.props} />}
      </div>
      {type !== "adjust" && names}
      {isBuy && !entry && <CheckBox label="It has not arrived yet" checked={waits} onChange={({ target }) => setWaits(target.checked)} />}
      <Fold title="More" open={Boolean(entry && (isForeign || before.received || before.discount || before.other || entry.stated_total || entry.note || (isBuy && (entry.reference || tracking))))}>
        <div className="money-form">
          <div className="money-pair">
            <CurrencySelect value={currency} onChange={setCurrency} />
            {isForeign && <RateField currency={currency} amount={worth === 0 ? null : Math.abs(worth) / 100} was={was} {...rate.props} />}
            {type !== "adjust" && <TextField label="Order number" autoComplete="off" value={reference} onChange={({ target }) => setReference(target.value)} />}
            {moments && <TextField label="Tracking code" autoComplete="off" maxLength={120} value={tracking} onChange={({ target }) => setTracking(target.value)} />}
            {isSale && <AmountField label="Postage the buyer paid" {...got.props} />}
            {type !== "adjust" && type !== "expense" && <AmountField label={isSale ? "Discount you gave" : "Discount"} {...discount.props} />}
            {type !== "adjust" && type !== "expense" && <AmountField label="Other costs" {...more.props} />}
            {isBuy && entry && <AmountField label="Total, if it differs" hint="Counts instead of the sum" {...stated.props} />}
          </div>
          <TextArea label="Notes" rows={2} value={note} onChange={({ target }) => setNote(target.value)} />
        </div>
      </Fold>
      {editing === null && lines.length > 1 && total !== null && <p className="money-total"><span>{isSale ? "You keep" : "Together"}</span><b>{money(total / 100, currency)}</b></p>}
      {isBuy && entry && <p className="small">A new price or fee changes the cost of these cards in Profit and loss. Your copies stay.</p>}
      {entry?.taken_from.map((text) => <p key={text} className="small">{text}</p>)}
      {isLost && (
        <Decision
          reason={stopped || undefined}
          action={<Button small onClick={() => { setLines(lines.map((line) => ({ ...line, takes: [] }))); setWithout(true); }}>Take none out</Button>}
        >
          &apos;{collectionName(file!)}&apos; was deleted or renamed, so the cards cannot be taken out of it. The sale itself can still be saved.
        </Decision>
      )}
      {duplicate !== undefined ? (
        <Decision reason={change.problem} action={<><ButtonLink small to={`/money/purchases/${duplicate}`}>Show it</ButtonLink><Button small busy={busy} onClick={() => save(form.current!, true)}>Save anyway</Button></>}>
          This order number is already recorded.
        </Decision>
      ) : isOutdated && now && sent && now.revision !== entry?.revision ? (
        <Outdated key={now.revision} reason={change.problem} now={now} mine={sent} busy={busy} onTheirs={onAgain} onMine={() => save(form.current!, false, now)} />
      ) : <MoneyNotSaved change={change} onClose={onClose} />}
    </form>
  );
}

/** Another device was faster. Nothing is written over before somebody has seen both. */
function Outdated({ reason, now, mine, busy, onTheirs, onMine }: { reason: unknown; now: EntryDetail; mine: EntryInput; busy: boolean; onTheirs: () => void; onMine: () => void }) {
  const found = differences(now, mine);
  return (
    <Decision reason={reason} action={<><Button small onClick={onTheirs}>Use the other one</Button><Button small busy={busy} onClick={onMine}>Save mine</Button></>}>
      <b>This entry was changed meanwhile.</b> Nothing is saved yet.
      {found.length === 0 ? " Both say the same." : (
        <ul className="money-bullets">{found.map((one) => <li key={one.label}><b>{one.label}:</b> now {one.now || "empty"}<small>yours {one.mine || "empty"}</small></li>)}</ul>
      )}
    </Decision>
  );
}

/** The entry with the same order number, if that is why it was not saved. */
function existingId(error: unknown): string | undefined {
  const current = error instanceof ApiError ? (error.current as { existing_id?: unknown } | undefined) : undefined;
  return typeof current?.existing_id === "string" ? current.existing_id : undefined;
}

function LineShown({ line, currency, onChange }: { line: FormLine; currency: string; onChange: () => void }) {
  const { picture, icon } = useEntryPicture(line.item, line.image);
  const { name, code } = lineWords(line);
  return (
    <List>
      <Row
        before={<Thumb picture={picture} icon={icon} />}
        title={name}
        detail={[code, line.quantity > 0 && copies(line.quantity)].filter(Boolean).join(", ")}
        figure={line.cents === null ? <span className="money-unknown">not known</span> : money(line.cents / 100, currency)}
        actions={<Button look="quiet" small aria-label={`Change ${name}`} onClick={onChange}>Change</Button>}
      />
    </List>
  );
}
