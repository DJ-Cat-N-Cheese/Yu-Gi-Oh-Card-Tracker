import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { useChange } from "../../data/change";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Fold } from "../../ui/Fold";
import { Loading } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row } from "../../ui/Row";
import { type OldOrders as Preview, oldOrdersQuery, type Schemas, sayMoney } from "./data";
import { amount, copies, dayWords, isZero, platformName, signed, some } from "./words";

/** Orders of the older purchase list that are not in Profit and loss yet. */
export function OldOrdersNote({ count }: { count: number }) {
  const [open, setOpen] = useState(false);
  if (count === 0 && !open) return null;
  return (
    <>
      {count > 0 && <Note action={<Button small onClick={() => setOpen(true)}>See what happens</Button>}><b>{some(count, "older order")} {count === 1 ? "is" : "are"} not in Profit and loss yet.</b></Note>}
      <OldOrders open={open} onClose={() => setOpen(false)} />
    </>
  );
}

function OldOrders({ open, onClose }: { open: boolean; onClose: () => void }) {
  const client = useQueryClient();
  const { data, error, refetch } = useQuery({ ...oldOrdersQuery, enabled: open });
  const change = useChange({
    send: ({ token }: { token: string }, once) => take(api.POST("/api/v1/ledger/old-orders/move", { body: { token }, headers: once })),
    refreshes: ["purchases", "sealed", "collections"],
    onSaved: (done) => {
      sayMoney(client, "Older orders taken over", done);
      onClose();
    },
    onNotSaved: () => void refetch(), // the list may have changed since it was shown
  });
  return (
    <Dialog
      open={open} onClose={onClose} title="Take over older orders" wide
      actions={<>
        <Button onClick={onClose}>Not now</Button>
        <Button look="main" busy={change.busy} onClick={() => data && change.run({ token: data.token })}>{data ? `Take over ${some(data.orders.length, "order")}` : "Take over"}</Button>
      </>}
    >
      {data ? <Shown preview={data} /> : error ? <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>The older orders could not be loaded. {messageOf(error)}</Note> : <Loading lines={6} label="Loading the older orders" />}
      <NotSavedNote change={change} />
    </Dialog>
  );
}

const ACTION: Record<Schemas["OldOrderOut"]["action"], string> = { move: "Counts in Profit and loss", note: "Stays a note", linked: "Already there, only its details are added", there: "Already there" };

function Order({ order }: { order: Schemas["OldOrderOut"] }) {
  const changed = order.difference === null || !isZero(order.difference);
  return (
    <Row
      title={order.seller || platformName(order.platform) || "Purchase"}
      detail={<span className="money-detail">{[order.date ? dayWords(order.date) : "No date", platformName(order.platform), copies(order.copies), ACTION[order.action]].filter(Boolean).join(", ")}{order.reasons.map((reason) => <span key={reason} className="money-origin money-look">{reason}</span>)}</span>}
      figure={<span>{amount(order.new_total, order.new_currency)}{changed && <small>before {amount(order.old_total, order.currency)}</small>}</span>}
    />
  );
}

function Shown({ preview }: { preview: Preview }) {
  const unclear = new Set(preview.unclear.map(({ order_id: id }) => id));
  const plain = preview.orders.filter(({ order_id: id }) => !unclear.has(id));
  return (
    <div className="money-form money-rows">
      <p>Nothing is lost: each order keeps its notes, documents and cards. Undo takes all of it back.</p>
      <table className="money-table">
        <thead><tr><th scope="col">Currency</th><th scope="col" className="num">Until now</th><th scope="col" className="num">Then</th><th scope="col" className="num">Difference</th></tr></thead>
        <tbody>{preview.totals.map((one) => <tr key={one.currency}><td>{one.currency}</td><td className="num">{amount(one.old_total, one.currency)}</td><td className="num">{amount(one.new_total, one.currency)}</td><td className="num">{signed(one.difference, one.currency)}</td></tr>)}</tbody>
      </table>
      {preview.unclear.length > 0 && <section aria-label="Please look"><h3>Please look ({preview.unclear.length})</h3><p className="small">None of them needs an answer now. You can change each one afterwards.</p><List>{preview.unclear.map((one) => <Order key={one.order_id} order={one} />)}</List></section>}
      {plain.length > 0 && <Fold title={`Without questions (${plain.length})`}><List>{plain.map((one) => <Order key={one.order_id} order={one} />)}</List></Fold>}
      {preview.new_products.length > 0 && <Fold title={`New sealed products (${preview.new_products.length})`}><ul className="money-bullets">{preview.new_products.map((name) => <li key={name}>{name}</li>)}</ul></Fold>}
      {preview.not_in_collection.length > 0 && (
        <Fold title={`Bought, but not in a collection (${preview.not_in_collection.length})`}>
          <p className="small">Sold, given away or entered twice. They count as yours until a sale or a loss is recorded.</p>
          <ul className="money-bullets">{preview.not_in_collection.map((one) => <li key={one.item}>{one.label}, {copies(one.copies)}</li>)}</ul>
        </Fold>
      )}
    </div>
  );
}
