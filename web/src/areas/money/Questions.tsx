import { type FormEvent, useId, useState } from "react";

import type { useChange } from "../../data/change";
import { today } from "../../data/money";
import { collectionName } from "../../data/openCollection";
import { Button } from "../../ui/Button";
import { Chip, Chips } from "../../ui/Chip";
import { Dialog } from "../../ui/Dialog";
import { AmountField, DateField, RadioList, Select, Switch, TextField } from "../../ui/Field";
import { Link } from "../../ui/Link";
import { Note } from "../../ui/Note";
import { fieldsReady, useField } from "../../ui/useField";
import { isListed } from "../../ui/useRate";
import { useAmount, useDay } from "../../ui/useReadField";
import { signOf } from "../../data/currency";
import { type EntryDetail, useArrived, useReport } from "./data";
import { MoneyNotSaved } from "./MoneyNotSaved";
import { copies, lineWords, number, REASONS, some, textOf } from "./words";

type Asked = { open: boolean; entry: EntryDetail; onClose: () => void };
type Removal = Pick<ReturnType<typeof useChange<{ cards: boolean; prices?: boolean }, unknown>>, "run" | "busy" | "problem" | "again" | "settle" | "dismiss">;

/** Takes the note of a refusal with it, or it would stand there the next time. One that may be saved stays, with its "Try again". */
const closing = (change: { dismiss: () => void }, onClose: () => void) => () => {
  change.dismiss();
  onClose();
};

/** Asked, because there are two answers: what becomes of the cards. */
export function Remove({ open, entry, change, onClose: onClosed }: Asked & { change: Removal }) {
  const onClose = closing(change, onClosed);
  const [cards, setCards] = useState(false);
  const [prices, setPrices] = useState(false);
  const { prices_given: given, prices_changed: changed } = entry;
  // Cards are in collections, sealed products on the shelf; sleeves and the like are nowhere, so none of them "stays".
  const cardLines = entry.line_list.filter(({ item }) => !item || item.kind === "card");
  const all = cardLines.reduce((sum, { quantity }) => sum + quantity, 0);
  const added = cardLines.reduce((sum, { removable }) => sum + removable, 0);
  const sealed = entry.line_list.filter(({ item }) => item?.kind === "sealed");
  const boxes = sealed.reduce((sum, { in_stock }) => sum + in_stock, 0);
  const boxesGone = sealed.reduce((sum, { quantity, in_stock, expected }) => sum + quantity - in_stock - expected, 0);
  const gone = entry.used_by.filter(({ type }) => type !== "open").reduce((sum, { copies: count }) => sum + count, 0) - boxesGone;
  const openings = entry.used_by.filter(({ type }) => type === "open");
  const isNote = entry.state === "undone" || entry.state === "no_date";
  const blocked = openings.length > 0;
  const away = gone > 0 && `${number(gone)} of ${number(all)} are gone already and stay in their entries`;
  const what = boxes === 0 ? "cards" : added === 0 ? "sealed products" : "cards and sealed products";
  const both = (inCollections: number) => [added > 0 && some(inCollections, "card"), some(boxes, "sealed product")].filter(Boolean).join(" and ");
  const [stay, staying] = boxes === 0 ? [copies(all - gone), all - gone] : [both(all - gone), boxes + (added > 0 ? all - gone : 0)];
  const leave = boxes === 0 ? away || `${copies(added)} leave the collection` : [away, `${both(added)} ${boxes + added === 1 ? "leaves" : "leave"}`].filter(Boolean).join(". ");
  return (
    <Dialog
      open={open} onClose={onClose} title="Delete this order?"
      actions={<>
        <Button onClick={onClose}>{blocked ? "Close" : "Cancel"}</Button>
        {!blocked && <Button look="confirm" busy={change.busy} onClick={() => change.run({ cards: cards && added > 0, prices: prices && given > 0 })}>Delete order</Button>}
      </>}
    >
      {blocked ? (
        <Note kind="warn">
          {openings.length === 1 ? "A product" : `${number(openings.length)} products`} of this order {openings.length === 1 ? "was" : "were"} opened: {openings.map(({ label }) => label).join(", ")}. The cards from it take their cost from this order. Undo the opening under <Link to="/sealed">Sealed products</Link> first.
        </Note>
      ) : isNote ? <p>{entry.state === "undone" ? "Its import was undone, so only the note goes." : "It counts nowhere, so no figure changes."}</p> : added === 0 && boxes === 0 ? (
        <p>Only the order goes. Cards of it that are in a collection stay there. {away ? `${away}, with an unknown cost.` : "What you paid is no longer counted."}</p>
      ) : (
        <div className="money-choice"><RadioList
          label={`What happens to the ${what}`} value={cards ? "remove" : "keep"} onChange={(value) => setCards(value === "remove")}
          options={[
            { value: "keep", label: <><b>Keep the {what}</b><small>{stay} {boxes > 0 && staying === 1 ? "stays, its" : "stay, their"} cost becomes unknown</small></> },
            { value: "remove", label: <><b>Remove the {what} too</b><small>{leave}</small></> },
          ]}
        /></div>
      )}
      {!blocked && given > 0 && (
        <Switch label={`Take back the price it gave to ${copies(given)} you had before`} checked={prices} onChange={({ target }) => setPrices(target.checked)} />
      )}
      {!blocked && changed > 0 && <p className="small">The price of {copies(changed)} you had before was changed since, so it stays.</p>}
      <MoneyNotSaved change={change} onClose={onClose} />
    </Dialog>
  );
}

/**
 * What a question is about follows the entry until somebody enters or saves something. From then on it stays as it was
 * shown, and the server refuses it if the entry was changed in between. Each such refusal lets it start from the present
 * entry once: the note of the refusal stays longer, and what is entered after it is held again.
 */
function useSeen<Seen extends { revision: number | null }>(now: Seen, { problem }: { problem?: { conflict?: boolean } | undefined }): [Seen, () => void] {
  const [held, setHeld] = useState<Seen>();
  const [answered, setAnswered] = useState(problem); // one that was there before this window was opened is no matter of it
  if (problem?.conflict && problem !== answered && held?.revision !== now.revision) {
    setAnswered(problem);
    setHeld(undefined);
  }
  return [held ?? now, () => setHeld(held ?? now)];
}

export function Arrived({ open, entry, onClose: onClosed }: Asked) {
  const form = useId();
  const change = useArrived(entry, onClosed);
  const onClose = closing(change, onClosed);
  return (
    <Dialog
      open={open} onClose={onClose} title="What arrived?"
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={change.busy}>Save</Button></>}
    >
      <ArrivedForm id={form} entry={entry} change={change} onClose={onClose} />
    </Dialog>
  );
}

/** More lines than this are not all asked for one by one. */
const MANY = 6;

function ArrivedForm({ id, entry, change, onClose }: { onClose: () => void; id: string; entry: EntryDetail; change: ReturnType<typeof useArrived> }) {
  const waiting = entry.line_list.filter(({ expected }) => expected > 0);
  // Everything, until somebody says otherwise.
  const [counts, setCounts] = useState<Record<string, string>>({});
  const [{ revision }, hold] = useSeen({ revision: entry.revision }, change);
  const [tried, setTried] = useState(false);
  const textFor = (line: { id: string; expected: number }) => counts[line.id] ?? `${line.expected}`;
  const wrong = (line: { id: string; expected: number }) => (/^\d+$/.test(textFor(line).trim()) && Number(textFor(line)) <= line.expected ? undefined : `Enter a number up to ${number(line.expected)}`);
  const [none, setNone] = useState(false);
  const goesInto = entry.goes_into;
  const isLong = waiting.length > MANY;
  const [all, setAll] = useState(isLong);
  const [into, setInto] = useState(goesInto !== null);
  const day = useDay({ past: true, start: entry.moments?.arrived?.slice(0, 10) ?? today(), check: (one) => (entry.date && one < entry.date ? "This is before the order" : undefined) });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    hold();
    setTried(true);
    if (waiting.some(wrong)) return;
    const lines = Object.fromEntries(waiting.map((line) => [line.id, Number(textFor(line))] as const).filter(([, count]) => count > 0));
    setNone(Object.keys(lines).length === 0);
    if (fieldsReady(event.currentTarget, [day]) && Object.keys(lines).length > 0) change.run({ body: { received_on: day.value!, lines, collection: into ? goesInto : null }, revision });
  };
  return (
    <form id={id} className="money-form" noValidate onInput={hold} onSubmit={submit}>
      <DateField label="Received" {...day.props} />
      {isLong && <Chips label="What arrived"><Chip on={all} onChange={() => { setAll(true); setCounts({}); }}>Everything, {copies(waiting.reduce((sum, { expected }) => sum + expected, 0))}</Chip><Chip on={!all} onChange={() => setAll(false)}>Only a part</Chip></Chips>}
      {!all && <fieldset className="money-ticks">
        <legend className="sr">Copies</legend>
        {waiting.map((line) => (
          <TextField key={line.id} label={`${lineWords(line).name}, of ${number(line.expected)}`} inputMode="numeric" autoComplete="off" value={textFor(line)} error={tried ? wrong(line) : undefined} onChange={({ target }) => setCounts({ ...counts, [line.id]: target.value })} />
        ))}
      </fieldset>}
      {goesInto !== null && <Switch label={`Put the cards into ${collectionName(goesInto)}`} checked={into} onChange={({ target }) => setInto(target.checked)} />}
      {!(goesInto !== null && into) && <p className="small">Only the order changes. No cards are added to a collection.</p>}
      {none && <Note kind="bad">Enter how many arrived.</Note>}
      <MoneyNotSaved change={change} onClose={onClose} />
    </form>
  );
}

const WRONG = ["missing", "lost", "damaged", "given_away"] as const;

/** What can go wrong with a purchase after it was sent; what the seller did not send is `ChangeOrder`. It becomes an entry of its own, so the order stays as it was. */
export function Report({ open, entry, onClose: onClosed }: Asked) {
  const form = useId();
  const change = useReport(onClosed);
  const onClose = closing(change, onClosed);
  return (
    <Dialog
      open={open} onClose={onClose} title="Something went wrong"
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={change.busy}>Save</Button></>}
    >
      <ReportForm id={form} entry={entry} change={change} onClose={onClose} />
    </Dialog>
  );
}

function ReportForm({ id, entry, change, onClose }: { onClose: () => void; id: string; entry: EntryDetail; change: ReturnType<typeof useReport> }) {
  const [reason, setReason] = useState<(typeof WRONG)[number]>("missing");
  const lines = entry.line_list.filter(({ item, quantity }) => item !== null && quantity > 0);
  const likely = lines.find(({ expected }) => expected > 0) ?? lines[0];
  const [chosen, setChosen] = useState<string>();
  const [seen, hold] = useSeen({ revision: entry.revision, at: likely?.id }, change);
  const line = lines.find(({ id: one }) => one === (chosen ?? seen.at)) ?? likely;
  const most = line?.quantity ?? 1;
  const count = useField("1", (text) => (/^[1-9]\d*$/.test(text.trim()) && Number(text) <= most ? undefined : `Enter a number up to ${most}`));
  const back = useAmount({ currency: signOf(entry.currency), strict: true, optional: true });
  const day = useDay({ past: true, start: today() });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    hold();
    if (!fieldsReady(event.currentTarget, [count, back, day]) || !line?.item) return;
    const quantity = Number(count.value);
    change.run({
      revision: seen.revision,
      words: `${REASONS[reason]}: ${lineWords(line).name}`,
      body: {
        type: "adjust", date: day.value!, currency: entry.currency, fx_rate: isListed(entry.fx_source) ? null : entry.fx_rate, platform: entry.platform, counterparty: entry.counterparty, note: "",
        lines: [{ item: line.item, label: line.label, quantity, amount: textOf(back.value), reason, sources: [{ lot: `${entry.transaction_id}:${line.id}`, quantity }] }],
      },
    });
  };
  return (
    <form id={id} className="money-form" noValidate onInput={hold} onSubmit={submit}>
      <Select label="What happened" value={reason} onChange={({ target }) => setReason(target.value as typeof reason)}>
        {WRONG.map((one) => <option key={one} value={one}>{REASONS[one]}</option>)}
      </Select>
      <Select label="Which item" value={line?.id} onChange={({ target }) => setChosen(target.value)}>
        {lines.map((one) => <option key={one.id} value={one.id}>{[lineWords(one).name, lineWords(one).code].filter(Boolean).join(", ")}</option>)}
      </Select>
      <div className="money-pair">
        <TextField label={`Copies, of ${number(most)}`} inputMode="numeric" autoComplete="off" {...count.props} />
        <AmountField label="Money back, if any" {...back.props} />
        <div className="money-day"><DateField label="Date" {...day.props} /></div>
      </div>
      {["lost", "damaged", "given_away"].includes(reason) && <p className="small">Your collection stays as it is. Take the copies out on the card page.</p>}
      <MoneyNotSaved change={change} onClose={onClose} />
    </form>
  );
}
