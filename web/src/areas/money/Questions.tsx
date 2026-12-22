import { type FormEvent, useId, useState } from "react";

import type { useChange } from "../../data/change";
import { today } from "../../data/money";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { AmountField, CheckBox, DateField, RadioList, Select, TextField } from "../../ui/Field";
import { Link } from "../../ui/Link";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { fieldsReady, useField } from "../../ui/useField";
import { useAmount, useDay } from "../../ui/useReadField";
import { signOf } from "../../data/currency";
import { type EntryDetail, useArrived, useReport } from "./data";
import { copies, lineWords, number, REASONS, textOf } from "./words";

type Asked = { open: boolean; entry: EntryDetail; onClose: () => void };
type Removal = Pick<ReturnType<typeof useChange<{ cards: boolean }, unknown>>, "run" | "busy" | "problem" | "again" | "settle" | "dismiss">;

/** Asked, because there are two answers: what becomes of the cards. */
export function Remove({ open, entry, change, onClose }: Asked & { change: Removal }) {
  const [cards, setCards] = useState(false);
  const all = entry.line_list.reduce((sum, { quantity }) => sum + quantity, 0);
  const added = entry.line_list.reduce((sum, { quantity, added_to_collection: here }) => sum + (here ? quantity : 0), 0);
  const gone = entry.used_by.filter(({ type }) => type !== "open").reduce((sum, { copies: some }) => sum + some, 0);
  const openings = entry.used_by.filter(({ type }) => type === "open");
  const isNote = entry.state === "undone" || entry.state === "no_date";
  const blocked = openings.length > 0;
  const away = gone > 0 && `${number(gone)} of ${number(all)} are gone already and stay in their entries`;
  return (
    <Dialog
      open={open} onClose={onClose} title="Delete this order?"
      actions={<>
        <Button onClick={onClose}>{blocked ? "Close" : "Cancel"}</Button>
        {!blocked && <Button look="confirm" busy={change.busy} onClick={() => change.run({ cards: cards && added > 0 })}>Delete order</Button>}
      </>}
    >
      {blocked ? (
        <Note kind="warn">
          {openings.length === 1 ? "A product" : `${number(openings.length)} products`} of this order {openings.length === 1 ? "was" : "were"} opened: {openings.map(({ label }) => label).join(", ")}. The cards from it take their cost from this order. Undo the opening under <Link to="/sealed">Sealed products</Link> first.
        </Note>
      ) : isNote ? <p>{entry.state === "undone" ? "Its import was undone, so only the note goes." : "It counts nowhere, so no figure changes."}</p> : added === 0 ? (
        <p>{gone < all && <>{copies(all - gone)} stay as they are, only their cost becomes unknown. </>}{away && `${away}.`}</p>
      ) : (
        <div className="money-choice"><RadioList
          label="What happens to the cards" value={cards ? "remove" : "keep"} onChange={(value) => setCards(value === "remove")}
          options={[
            { value: "keep", label: <><b>Keep the cards</b><small>{copies(all - gone)} stay, their cost becomes unknown</small></> },
            { value: "remove", label: <><b>Remove the cards too</b><small>{away || `${copies(added)} leave the collection`}</small></> },
          ]}
        /></div>
      )}
      {!blocked && !isNote && added === 0 && <p className="small">This order added no cards to a collection, so there are none to remove.</p>}
      <NotSavedNote change={change} />
    </Dialog>
  );
}

export function Arrived({ open, entry, onClose }: Asked) {
  const form = useId();
  const change = useArrived(entry, onClose);
  return (
    <Dialog
      open={open} onClose={onClose} title="What arrived?"
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={change.busy}>Save</Button></>}
    >
      <ArrivedForm id={form} entry={entry} change={change} />
    </Dialog>
  );
}

function ArrivedForm({ id, entry, change }: { id: string; entry: EntryDetail; change: ReturnType<typeof useArrived> }) {
  const waiting = entry.line_list.filter(({ expected }) => expected > 0);
  const [out, setOut] = useState<readonly string[]>([]);
  const [none, setNone] = useState(false);
  const day = useDay({ past: true, start: today() });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const lines = Object.fromEntries(waiting.filter((line) => !out.includes(line.id)).map((line) => [line.id, line.expected]));
    setNone(Object.keys(lines).length === 0);
    if (fieldsReady(event.currentTarget, [day]) && Object.keys(lines).length > 0) change.run({ received_on: day.value!, lines });
  };
  return (
    <form id={id} className="money-form" noValidate onSubmit={submit}>
      <DateField label="Received" {...day.props} />
      <fieldset className="money-ticks">
        <legend className="sr">Copies</legend>
        {waiting.map((line) => (
          <CheckBox key={line.id} label={`${lineWords(line).name}${line.expected > 1 ? ` ×${number(line.expected)}` : ""}`} checked={!out.includes(line.id)} onChange={({ target }) => setOut(target.checked ? out.filter((one) => one !== line.id) : [...out, line.id])} />
        ))}
      </fieldset>
      {none && <Note kind="bad">Choose what arrived.</Note>}
      <NotSavedNote change={change} />
    </form>
  );
}

const WRONG = ["not_sent", "missing", "cancelled", "lost", "damaged", "given_away", "refund"] as const;

/** What can go wrong with a purchase. It becomes an entry of its own, so the order stays as it was. */
export function Report({ open, entry, onClose }: Asked) {
  const form = useId();
  const change = useReport(onClose);
  return (
    <Dialog
      open={open} onClose={onClose} title="Something went wrong"
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={change.busy}>Save</Button></>}
    >
      <ReportForm id={form} entry={entry} change={change} />
    </Dialog>
  );
}

function ReportForm({ id, entry, change }: { id: string; entry: EntryDetail; change: ReturnType<typeof useReport> }) {
  const [reason, setReason] = useState<(typeof WRONG)[number]>("not_sent");
  const lines = entry.line_list.filter(({ item, quantity }) => item !== null && quantity > 0);
  const [at, setAt] = useState((lines.find(({ expected }) => expected > 0) ?? lines[0])?.id);
  const line = lines.find((one) => one.id === at);
  const most = line?.quantity ?? 1;
  const isMoney = reason === "refund";
  const count = useField("1", (text) => (/^[1-9]\d*$/.test(text.trim()) && Number(text) <= most ? undefined : `Enter a number up to ${most}`));
  const back = useAmount({ currency: signOf(entry.currency), strict: true, optional: !isMoney, check: (cents) => (isMoney && cents === 0 ? "Enter what came back" : undefined) });
  const day = useDay({ past: true, start: today() });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [...(isMoney ? [] : [count]), back, day]) || !line?.item) return;
    const quantity = isMoney ? 0 : Number(count.value);
    change.run({
      words: `${REASONS[reason]}: ${lineWords(line).name}`,
      body: {
        type: "adjust", date: day.value!, currency: entry.currency, fx_rate: entry.fx_rate, platform: entry.platform, counterparty: entry.counterparty, note: "",
        lines: [{ item: line.item, label: line.label, quantity, amount: textOf(back.value), reason, sources: [{ lot: `${entry.transaction_id}:${line.id}`, quantity }] }],
      },
    });
  };
  return (
    <form id={id} className="money-form" noValidate onSubmit={submit}>
      <Select label="What happened" value={reason} onChange={({ target }) => setReason(target.value as typeof reason)}>
        {WRONG.map((one) => <option key={one} value={one}>{REASONS[one]}</option>)}
      </Select>
      <Select label="Which item" value={at} onChange={({ target }) => setAt(target.value)}>
        {lines.map((one) => <option key={one.id} value={one.id}>{[lineWords(one).name, lineWords(one).code].filter(Boolean).join(", ")}</option>)}
      </Select>
      <div className="money-pair">
        {!isMoney && <TextField label={`Copies, of ${number(most)}`} inputMode="numeric" autoComplete="off" {...count.props} />}
        <AmountField label={isMoney ? "Money back" : "Money back, if any"} {...back.props} />
        <div className="money-day"><DateField label="Date" {...day.props} /></div>
      </div>
      {!isMoney && ["lost", "damaged", "given_away"].includes(reason) && <p className="small">Your collection stays as it is. Take the copies out on the card page.</p>}
      <NotSavedNote change={change} />
    </form>
  );
}
