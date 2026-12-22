import { type FormEvent, useId, useState } from "react";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import { useChange } from "../../data/change";
import { today } from "../../data/money";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { AmountField, DateField, TextField } from "../../ui/Field";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { say } from "../../ui/say";
import { fieldsReady } from "../../ui/useField";
import { useAmount, useDay } from "../../ui/useReadField";
import type { Product } from "./words";

type Point = components["schemas"]["PricePointIn"];

/** An own price for a product that no source knows. The same window as for a printing on the card page. */
export function PriceDialog({ open, product, onClose }: { open: boolean; product: Product | undefined; onClose: () => void }) {
  const form = useId();
  const change = useChange<Point, unknown>({
    send: (body, once) => take(api.POST("/api/v1/prices/points", { body, headers: once })),
    refreshes: ["sealed", "purchases"],
    onSaved: () => {
      say("Price saved");
      onClose();
    },
  });
  return (
    <Dialog
      open={open && product !== undefined} onClose={onClose} title="Enter a price"
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={change.busy}>Save price</Button></>}
    >
      {product && <PriceForm id={form} name={product.product.name} onSave={change.run} />}
      <NotSavedNote change={change} />
    </Dialog>
  );
}

function PriceForm({ id, name, onSave }: { id: string; name: string; onSave: (point: Point) => void }) {
  const amount = useAmount({ check: (cents) => (cents > 0 ? undefined : "Enter an amount above 0") });
  const day = useDay({ start: today(), past: true });
  const [place, setPlace] = useState("");
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [amount, day])) return;
    const from = place.trim();
    const isLink = /^https?:\/\/\S+$/i.test(from);
    onSave({
      subject: { kind: "product", name }, source: "manual", currency: "EUR", price: amount.value! / 100, observed_at: day.value!, price_type: "trend",
      ...(isLink && { source_url: from }), ...(from && !isLink && { extra: { note: from } }),
    });
  };
  return (
    <form id={id} className="sealed-form" noValidate onSubmit={submit}>
      <p className="small">{name}</p>
      <AmountField label="Price for one closed copy" {...amount.props} />
      <DateField label="On" {...day.props} />
      <TextField label="Where from, optional" placeholder="Shop or link" value={place} onChange={({ target }) => setPlace(target.value)} />
      <p className="small">Shown as your own price until a source has one. It belongs to this name: if you rename the product, enter it again.</p>
    </form>
  );
}
