import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";

import { today } from "../../data/money";
import { missingWords } from "../../data/orderWords";
import { Button, ButtonLink } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Loading } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { type LineChange, LineForm, RefundForm } from "../../ui/OrderChange";
import { isListed } from "../../ui/useRate";
import { type EntryDetail, type EntryLine, entryQuery, orderPreviewQuery, reasonOf, useChangeOrder, useCorrect, useRemove } from "./data";
import { inputOf, linesOf } from "./formLines";
import { MoneyNotSaved } from "./MoneyNotSaved";
import { changesOf, lineOf, moneyBack, type OrderChange } from "./orderChanges";
import { amount, centsOf, lineWords, textOf } from "./words";

/** Beside a line whose copies did not come: the money for them, or the way to record it. */
export function RefundButtons({ line, entry }: { line: EntryLine; entry: EntryDetail }) {
  const [asks, setAsks] = useState<"new" | "waiting" | { entry: string }>();
  if (entry.type !== "buy" || entry.state !== "counted") return null;
  const { name } = lineWords(line);
  const back = line.never_came > 0 ? moneyBack(line) : [];
  // A parcel came, but not all of it: what is still on its way may never come.
  const isShort = line.expected > 0 && entry.line_list.some((one) => one.quantity - one.expected - one.never_came > 0);
  const close = () => setAsks(undefined);
  return (
    <>
      {back.map((one) => <Button key={one.entry_id} small aria-label={`${amount(one.amount, one.currency)} back for ${name}, change`} onClick={() => setAsks({ entry: one.entry_id })}>{amount(one.amount, one.currency)} back</Button>)}
      {line.never_came > 0 && back.length === 0 && <Button small aria-label={`Create refund for ${name}`} onClick={() => setAsks("new")}>Create refund</Button>}
      {isShort && <Button small aria-label={`${name} is missing`} onClick={() => setAsks("waiting")}>Missing</Button>}
      {asks === "new" && <NewRefund line={line} entry={entry} onClose={close} />}
      {asks === "waiting" && <Waiting line={line} entry={entry} onClose={close} />}
      {typeof asks === "object" && <OldRefund id={asks.entry} name={name} ordered={entry.date} onClose={close} />}
    </>
  );
}

type Asked = { line: EntryLine; entry: EntryDetail; onClose: () => void };

/** Looks at the change first, then saves exactly that. Nothing has to be asked for money, or for copies that nobody has yet. */
function useOneChange(entry: EntryDetail, onClose: () => void) {
  const [wanted, setWanted] = useState<OrderChange>();
  const changes = wanted ? [wanted] : [];
  const { data: preview, error, isFetching, isPending } = useQuery(orderPreviewQuery(entry.id, { changes, answers: {} }));
  const save = useChangeOrder(entry, onClose);
  const token = wanted && !isFetching ? preview?.token : undefined;
  const sent = useRef<OrderChange>(undefined);
  const { run } = save;
  useEffect(() => {
    if (!wanted || !token || sent.current === wanted) return;
    sent.current = wanted; // once for each press
    run({ changes: [wanted], answers: {}, token });
  }, [run, token, wanted]);
  const problem = wanted && !isFetching && (error ? reasonOf(error) : preview?.questions[0]?.words);
  return {
    // Only while nothing is known yet: a press while it is looked at again is kept, and saved with the new look.
    busy: save.busy || (wanted !== undefined && isPending),
    /** Nobody knows whether it was saved. Only "Try again" is left: a new preview would put it on top of itself. */
    isOpen: save.problem?.saved === "unknown",
    run: setWanted,
    notes: <>{problem && <Note kind="bad">{problem}</Note>}<MoneyNotSaved change={save} onClose={onClose} /></>,
  };
}

function NewRefund({ line, entry, onClose }: Asked) {
  const form = useId();
  const change = useOneChange(entry, onClose);
  const each = centsOf(line.unit_amount);
  return (
    <Dialog open onClose={onClose} title="Create refund" actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={change.busy} disabled={change.isOpen}>Create</Button></>}>
      <p>{lineWords(line).name}, {missingWords(line.never_came, line.quantity).toLowerCase()}</p>
      <RefundForm
        id={form} currency={entry.currency} ordered={entry.date} due={each === undefined ? null : each * line.never_came} day={today()}
        onDone={({ cents, day }) => change.run({ do: "refund", line: line.id, amount: textOf(cents), date: day, note: "" })}
      >{change.notes}</RefundForm>
    </Dialog>
  );
}

/** Copies that were still on their way when the rest arrived. */
function Waiting({ line, entry, onClose }: Asked) {
  const form = useId();
  const { name } = lineWords(line);
  const change = useOneChange(entry, onClose);
  const each = centsOf(line.unit_amount) ?? null;
  const done = (value: LineChange) => change.run(changesOf([{ line: line.id, change: value }], entry.line_list)[0]!);
  return (
    <Dialog open onClose={onClose} title={`${name} is missing`} actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={change.busy} disabled={change.isOpen}>Save</Button></>}>
      <LineForm
        id={form} library={undefined} currency={entry.currency} ordered={entry.date} day={today()} onNothing={onClose} onDone={done}
        line={{ ...lineOf(line, entry.currency), here: 0, ordered: line.expected, all: each === null ? null : each * line.expected }}
      >{change.notes}</LineForm>
    </Dialog>
  );
}

/** A refund that is recorded: another amount or day, or none. The copies stay missing. */
function OldRefund({ id, name, ordered, onClose }: { id: string; name: string; ordered: string | null; onClose: () => void }) {
  const { data, error } = useQuery(entryQuery(id));
  if (data) return <Refund entry={data} name={name} ordered={ordered} onClose={onClose} />;
  return <Dialog open onClose={onClose} title="Refund" actions={<Button onClick={onClose}>Close</Button>}>{error ? <Note kind="bad">{reasonOf(error)}</Note> : <Loading lines={2} label="Loading the refund" />}</Dialog>;
}

function Refund({ entry: now, name, ordered, onClose }: { entry: EntryDetail; name: string; ordered: string | null; onClose: () => void }) {
  const form = useId();
  const [entry] = useState(now); // what is on the page when it is opened, see `revision`
  const correct = useCorrect(entry.id, onClose);
  const remove = useRemove(entry, onClose);
  const only = entry.line_list.length === 1 ? entry.line_list[0]! : undefined;
  const send = (cents: number | null, date: string) => correct.run({
    revision: entry.revision, again: false,
    body: {
      type: "adjust", date, currency: entry.currency, fx_rate: isListed(entry.fx_source) ? null : entry.fx_rate, platform: entry.platform, counterparty: entry.counterparty,
      reference: entry.reference, note: entry.note, extras: entry.extras, lines: linesOf(entry).map((line) => inputOf({ ...line, cents }, "adjust")),
    },
  });
  if (!only) {
    return (
      <Dialog open onClose={onClose} title="Refund" actions={<><Button onClick={onClose}>Cancel</Button><ButtonLink look="main" to={`/money/purchases/${entry.id}`}>Show it</ButtonLink></>}>
        <p>This money came back for several items together.</p>
      </Dialog>
    );
  }
  return (
    <Dialog
      open onClose={onClose} title="Refund"
      actions={<>
        <Button look="quiet" disabled={correct.busy || remove.busy} onClick={() => (only.quantity === 0 ? remove.run({ cards: false }) : send(null, entry.date!))}>Remove refund</Button>
        <Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={correct.busy || remove.busy}>Done</Button>
      </>}
    >
      <p>{name}</p>
      <RefundForm id={form} currency={entry.currency} ordered={ordered} due={null} before={{ cents: centsOf(only.amount) ?? 0, day: entry.date }} day={today()} onDone={({ cents, day }) => send(cents, day)}>
        <MoneyNotSaved change={correct} onClose={onClose} /><MoneyNotSaved change={remove} onClose={onClose} />
      </RefundForm>
    </Dialog>
  );
}
