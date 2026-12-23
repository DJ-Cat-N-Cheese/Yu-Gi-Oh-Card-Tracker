import { useId, useState } from "react";

import type { Library } from "../../data/library";
import { longDate, today } from "../../data/money";
import { missingWords } from "../../data/orderWords";
import type { CardPrinting } from "../../data/printings";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { type Addition, AdditionForm, Changeable, dayFor, type Item, itemName, type Line, type LineChange, LineForm, type Money, MoneyForm, RefundForm } from "../../ui/OrderChange";
import { List, Row, Thumb } from "../../ui/Row";
import { type Amount, type Draft, type ImportRow, type RowChange, type RowNew, useDraftChange } from "./data";
import { amount, amountOf, centsOf, foundWords, goneOf } from "./words";

const itemOf = (row: ImportRow): Item => ({
  kind: row.kind === "sealed" || row.kind === "accessory" ? row.kind : "card", printing: row.printing, name: row.name,
  product: row.product ?? (row.new_product ? { id: "", name: row.new_product.name } : null), language: row.language ?? "", condition: row.condition ?? "", first: row.first_edition,
});
const lineOf = (row: ImportRow): Line => ({
  item: itemOf(row), here: row.arrived, ordered: row.quantity,
  each: centsOf(row.unit_amount) ?? null, all: centsOf(row.line_amount) ?? null,
});

const choiceOf = (printing: CardPrinting) => ({ card_id: printing.card_id, variant_id: printing.variant_id! });
/** Only what is different, so that nothing another device changed meanwhile is written over. */
function itemChange(item: Item, was?: Item): RowChange {
  const product = item.product?.id;
  return {
    ...(item.kind === "card" && item.printing && (item.printing.card_id !== was?.printing?.card_id || item.printing.variant_id !== was.printing.variant_id) && { printing: choiceOf(item.printing) }),
    ...(product && product !== was?.product?.id && { product_id: product }),
    ...(item.kind === "accessory" && item.name.trim() !== was?.name && { name: item.name.trim() }),
    ...(item.kind !== "accessory" && item.language && item.language !== was?.language && { language: item.language }),
    ...(item.kind === "card" && item.condition && item.condition !== was?.condition && { condition: item.condition }),
    ...(item.kind === "card" && item.first !== null && item.first !== was?.first && { first_edition: item.first }),
  };
}

/** Written as one number; older imports can still have the other two. */
export const ONLY_MISSING = { missing: 0, cancelled: 0 } as const;

function rowChange(row: ImportRow, change: LineChange): RowChange {
  const money = { refunded: amountOf(change.back ?? null), refunded_on: change.day ?? null, note: change.note };
  if (change.what === "gone") return { ...ONLY_MISSING, not_sent: change.copies, ...money };
  return {
    sent: change.what === "replace" ? "replaced" : "changed", ...(change.copies < row.arrived && { quantity: change.copies }),
    ...(change.item && itemChange(change.item, itemOf(row))), ...(change.each !== undefined && { unit_amount: amountOf(change.each) }),
    note: change.note, ...((change.back !== undefined || (row.not_received.refunded !== null && change.copies === row.quantity)) && money),
  };
}

/** What was said about a line before, so that its window opens with it. */
const saidOf = (row: ImportRow): LineChange | undefined => {
  const [gone, { refunded }] = [goneOf(row), row.not_received];
  if (gone === 0 && !row.was && refunded === null && !row.note) return undefined;
  const back = centsOf(refunded);
  return {
    what: gone > 0 ? "gone" : row.was?.replaced ? "replace" : "change", copies: gone > 0 ? gone : row.arrived, note: row.note,
    ...(row.was?.replaced && gone === 0 && { item: itemOf(row) }), ...(back !== undefined && { back }), ...(row.refunded_on && { day: row.refunded_on }),
  };
};

interface Props { draft: Draft; library: Library | undefined; onClose: () => void }

/** One line of an order that was read rightly: something else came, or nothing. `onCorrect`: it was read wrongly. */
export function OrderRowDialog({ row, draft, library, onClose, onCorrect }: Props & { row: ImportRow; onCorrect: () => void }) {
  const form = useId();
  const change = useDraftChange(draft.id, onClose);
  // What the window was opened with. A change from elsewhere is refused once and said; pressed again, only what is different here is sent.
  const [seen] = useState({ row, revision: draft.revision });
  const revision = change.problem?.conflict ? draft.revision : seen.revision;
  const before = saidOf(seen.row);
  const isThere = foundWords(seen.row, draft.options) !== "";
  const day = dayFor(draft.order.date);
  const props = { id: form, library, currency: seen.row.currency };
  const title = itemName(itemOf(seen.row));
  return (
    <Dialog
      open onClose={onClose} title={title}
      actions={<>
        {seen.row.added ? <Button look="quiet" disabled={change.busy} onClick={() => change.run({ remove: row.id, revision })}>Take it out</Button>
          : before ? <Button look="quiet" disabled={change.busy} onClick={() => change.run({ row: row.id, change: { reset: true }, revision })}>As ordered</Button> : null}
        <Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={change.busy}>Done</Button>
      </>}
    >
      {seen.row.added ? (
        <AdditionForm
          {...props} before={{ item: itemOf(seen.row), copies: seen.row.quantity, each: centsOf(seen.row.unit_amount) ?? null, note: seen.row.note }}
          onDone={(value) => change.run({ row: row.id, change: { ...itemChange(value.item, itemOf(seen.row)), quantity: value.copies, unit_amount: amountOf(value.each), note: value.note }, revision })}
        ><NotSavedNote change={change} /></AdditionForm>
      ) : (
        <LineForm
          {...props} line={lineOf(seen.row)} before={before} ordered={draft.order.date} day={day} onNothing={onClose}
          onDone={(value) => change.run({ row: row.id, change: rowChange(seen.row, value), revision })}
        >
          {row.kind === "card" && row.arrived > 0 && (isThere || row.found > 0) && (
            <div><Button look="quiet" small disabled={change.busy} onClick={() => change.run({ row: row.id, change: { there: isThere ? 0 : row.arrived }, revision })}>{isThere ? "Not there yet, add as new" : "Already in my collection"}</Button></div>
          )}
          <div><Button look="quiet" small onClick={onCorrect}>It was read wrongly, or leave it out</Button></div>
          <NotSavedNote change={change} />
        </LineForm>
      )}
    </Dialog>
  );
}

/** What came back for the missing copies of a line: created, changed or taken out. */
export function RowRefund({ row, draft, onClose }: Omit<Props, "library"> & { row: ImportRow }) {
  const form = useId();
  const change = useDraftChange(draft.id, onClose);
  const [seen] = useState({ row, revision: draft.revision });
  const revision = change.problem?.conflict ? draft.revision : seen.revision;
  const { refunded, suggested_refund: due } = seen.row.not_received;
  const send = (cents: number | null, day: string | null) => change.run({ row: row.id, change: { refunded: amountOf(cents), refunded_on: day }, revision });
  return (
    <Dialog
      open onClose={onClose} title={refunded === null ? "Create refund" : "Refund"}
      actions={<>
        {refunded !== null && <Button look="quiet" disabled={change.busy} onClick={() => send(null, null)}>Remove refund</Button>}
        <Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={change.busy}>{refunded === null ? "Create" : "Done"}</Button>
      </>}
    >
      <p>{itemName(itemOf(seen.row))}, {missingWords(goneOf(seen.row), seen.row.quantity).toLowerCase()}</p>
      <RefundForm
        id={form} currency={seen.row.currency} ordered={draft.order.date} due={centsOf(due) ?? null} day={today()} onDone={({ cents, day }) => send(cents, day)}
        before={refunded === null ? undefined : { cents: centsOf(refunded)!, day: seen.row.refunded_on }}
      ><NotSavedNote change={change} /></RefundForm>
    </Dialog>
  );
}

const newRow = ({ item, copies, each, note }: Addition): RowNew => ({
  kind: item.kind, quantity: copies, unit_amount: amountOf(each), note,
  ...(item.kind === "card" && item.printing && { printing: choiceOf(item.printing), condition: item.condition, first_edition: item.first ?? false }),
  ...(item.kind === "sealed" && item.product && { product_id: item.product.id }), ...(item.kind === "accessory" && { name: item.name }), ...(item.kind !== "accessory" && { language: item.language }),
});

function AddDialog({ draft, library, onClose }: Props) {
  const form = useId();
  const change = useDraftChange(draft.id, onClose);
  return (
    <Dialog open onClose={onClose} title="Add an item" actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={change.busy}>Add</Button></>}>
      <AdditionForm id={form} library={library} currency={draft.order.currency} onDone={(value) => change.run({ add: newRow(value) })}><NotSavedNote change={change} /></AdditionForm>
    </Dialog>
  );
}

const amountOfMoney = ({ kind, cents, day, note }: Money): Amount => ({ kind, amount: amountOf(cents)!, date: day, note });

/** `at`: which of the amounts is changed; none of them: a new one. */
function MoneyDialog({ draft, at, onClose }: Omit<Props, "library"> & { at?: number | undefined }) {
  const form = useId();
  const change = useDraftChange(draft.id, onClose);
  const [seen] = useState({ all: draft.order.amounts, revision: draft.revision });
  const revision = change.problem?.conflict ? draft.revision : seen.revision;
  const all = change.problem?.conflict ? draft.order.amounts : seen.all;
  const now = at === undefined ? undefined : seen.all[at];
  // The list takes the place of the one before, so it is made from the one that is there.
  const where = now ? all.findIndex((one) => JSON.stringify(one) === JSON.stringify(now)) : -1;
  const send = (value?: Amount) => change.run({ draft: { order: { amounts: where < 0 ? [...all, ...(value ? [value] : [])] : all.flatMap((one, index) => (index !== where ? [one] : value ? [value] : [])) } }, revision });
  const cents = now ? centsOf(now.amount)! : 0;
  const paid = centsOf(draft.money.paid)! + (now?.kind === "refund" ? cents : -cents);
  return (
    <Dialog
      open onClose={onClose} title="Tip or refund"
      actions={<>
        {now && <Button look="quiet" disabled={change.busy} onClick={() => send()}>Take it out</Button>}
        <Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={change.busy}>{now ? "Done" : "Add"}</Button>
      </>}
    >
      <MoneyForm
        id={form} currency={draft.order.currency} ordered={draft.order.date} day={dayFor(draft.order.date)} paid={paid} onDone={(value) => send(amountOfMoney(value))}
        before={now && { kind: now.kind, cents, day: dayFor(now.date ?? draft.order.date), note: now.note }}
      ><NotSavedNote change={change} /></MoneyForm>
    </Dialog>
  );
}

export const AMOUNTS = { tip: "Tip", refund: "Money back", other: "Other costs" } as const;
export const amountName = ({ kind, amount: value }: Amount): string => (kind === "other" && Number(value) < 0 ? "Cheaper" : AMOUNTS[kind]);

/** Above the lines, so that they are found with a long order too: what came in addition, and money for the whole order. */
export function OrderExtras({ draft, library }: Omit<Props, "onClose">) {
  const [asks, setAsks] = useState<"item" | "money" | number>();
  const close = () => setAsks(undefined);
  const { amounts, currency } = draft.order;
  return (
    <>
      <div className="import-buttons"><Button small onClick={() => setAsks("item")}>Add an item</Button><Button small onClick={() => setAsks("money")}>Tip or refund</Button></div>
      {amounts.length > 0 && (
        <div className="import-rows"><List label="For the whole order">
          {amounts.map((one, index) => (
            <Row
              // oxlint-disable-next-line react/no-array-index-key -- two tips can be equal
              key={index} title={amountName(one)} before={<Thumb icon="value" />} figure={amount(one.kind === "refund" ? `-${one.amount}` : one.amount, currency)} actions={<Changeable />} onOpen={() => setAsks(index)}
              detail={[one.date && longDate(one.date), one.note || "for the whole order"].filter(Boolean).join(", ")}
            />
          ))}
        </List></div>
      )}
      {asks === "item" && <AddDialog draft={draft} library={library} onClose={close} />}
      {(asks === "money" || typeof asks === "number") && <MoneyDialog draft={draft} at={asks === "money" ? undefined : asks} onClose={close} />}
    </>
  );
}
