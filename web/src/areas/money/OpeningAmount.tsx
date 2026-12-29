import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useId, useState } from "react";

import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import { collectionName, useFormCollection } from "../../data/openCollection";
import { today } from "../../data/money";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { AmountField, DateField } from "../../ui/Field";
import { Fold } from "../../ui/Fold";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { fieldsReady } from "../../ui/useField";
import { useAmount, useDay } from "../../ui/useReadField";
import { useCloseAfterSave, useTellBusy } from "../../ui/useTellBusy";
import { reasonOf, type ResultLine, sayMoney, type Schemas } from "./data";
import { amount, copies, lineWords, textOf } from "./words";

type Preview = Schemas["OpeningAmountOut"];
const WAIT_MS = 400;
const SHOWN = 100;

/** One amount for everything whose cost nobody recorded, shared by today's value. */
export function OpeningAmount({ open, totals, collection, onClose }: { open: boolean; totals: ResultLine; collection: string | null; onClose: () => void }) {
  const form = useId();
  const [busy, setBusy] = useState(false);
  return (
    <Dialog
      open={open} onClose={onClose} title="Opening amount"
      actions={<><Button onClick={onClose}>Leave unknown</Button><Button look="main" type="submit" form={form} busy={busy}>Save</Button></>}
    >
      <Form id={form} totals={totals} collection={collection} onBusy={setBusy} onDone={onClose} />
    </Dialog>
  );
}

function Form({ id, totals: now, collection: opened, onBusy, onDone }: { id: string; totals: ResultLine; collection: string | null; onBusy: (busy: boolean) => void; onDone: () => void }) {
  const client = useQueryClient();
  const [totals] = useState(now); // of the collection the window was opened for
  const paid = useAmount({ strict: true });
  const since = useDay({ past: true, start: today() });
  const [missing, setMissing] = useState(false);
  const { file: collection = null, isGone } = useFormCollection(opened); // if it is deleted, the amount is not shared over all of them
  const collections = collection === null ? null : [collection];
  const wanted = paid.value !== null && since.value !== null ? `${textOf(paid.value)} ${since.value}` : null;
  const [asked, setAsked] = useState<string | null>(null);
  useEffect(() => {
    const timer = setTimeout(() => setAsked(wanted), WAIT_MS);
    return () => clearTimeout(timer);
  }, [wanted]);
  const { data, error, refetch } = useQuery({
    queryKey: ["purchases", "opening-amount", asked, collection],
    enabled: asked !== null,
    queryFn: async () => {
      const [value, date] = asked!.split(" ") as [string, string];
      return (await take(api.POST("/api/v1/ledger/opening-amount", { body: { amount: value, date, collections, preview: true } }))) as Preview;
    },
  });
  const preview = asked === wanted ? data : undefined;
  const close = useCloseAfterSave(onDone);
  const change = useChange({
    send: ({ token, value, date }: { token: string; value: string; date: string }, once) =>
      take(api.POST("/api/v1/ledger/opening-amount", { body: { amount: value, date, collections, preview: false, token }, headers: once })) as Promise<Schemas["OpeningAmountSaved"]>,
    refreshes: ["purchases", "sealed", "collections"],
    onSaved: (done) => {
      sayMoney(client, done ? `Opening amount shared over ${copies(done.copies)}` : "Opening amount saved", done);
      close();
    },
    onNotSaved: () => void refetch(),
  });
  const { busy } = change;
  useTellBusy(busy, onBusy);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [paid, since])) return;
    setMissing(!preview);
    if (preview && !isGone) change.run({ token: preview.token, value: textOf(paid.value)!, date: since.value! });
  };
  const value = totals.held_value_unknown_cost;
  return (
    <form id={id} className="money-form" noValidate onSubmit={submit}>
      <p><b>{copies(totals.unknown.copies_held)}{value !== null && `, ${amount(value)} today,`}</b> have no cost. You can give them one amount together, or leave it.</p>
      <AmountField label="Paid for all of them, about" {...paid.props} />
      <DateField label="Owned since" hint="Earlier sales cannot use these copies" {...since.props} />
      {isGone && <Note kind="warn">&apos;{collectionName(collection!)}&apos; was deleted or renamed, so nothing can be shared over its cards.</Note>}
      {error && !isGone && <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>The shares could not be worked out. {reasonOf(error)}</Note>}
      {preview && !isGone && (
        <>
          <Fold title={`What each copy gets (${preview.copies})`}>
            <ul className="money-bullets">
              {preview.rows.slice(0, SHOWN).map((row) => <li key={`${row.item.key} ${row.lot_id} ${row.amount} ${JSON.stringify(row.item.facets)}`}>{row.quantity > 1 && `${row.quantity} × `}{lineWords({ item: row.item, label: "" }).name}: {amount(row.amount)}{row.value_each === null && ", no price today"}</li>)}
              {preview.rows.length > SHOWN && <li>and {preview.rows.length - SHOWN} more</li>}
            </ul>
          </Fold>
          {preview.left_out.length > 0 && (
            <Fold title={`Stay unknown (${preview.left_out.reduce((sum, { quantity }) => sum + quantity, 0)})`}>
              <ul className="money-bullets">{preview.left_out.slice(0, SHOWN).map((row) => <li key={`${row.transaction_id} ${row.item.key}`}>{lineWords({ item: row.item, label: "" }).name}: {row.reason}</li>)}</ul>
            </Fold>
          )}
          {preview.notes.map((note) => <p key={note} className="small">{note}</p>)}
        </>
      )}
      <p className="small">Shared by what each copy is worth today, and marked as estimated in Profit and loss. Change or remove it at any time.</p>
      {missing && wanted !== null && !preview && !error && !isGone && <Note>The shares are still being worked out. Press Save again in a moment.</Note>}
      <NotSavedNote change={change} />
    </form>
  );
}
