import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import type { Library } from "../../data/library";
import { today } from "../../data/money";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { AmountField, DateField, TextField } from "../../ui/Field";
import { Loading } from "../../ui/Loading";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { say } from "../../ui/say";
import { fieldsReady } from "../../ui/useField";
import { useAmount, useDay } from "../../ui/useReadField";
import { fullCardQuery, printingWords, type Schemas, variantOf } from "./queries";

/** An own price for a printing that no source knows, or knows wrong. */
export function EnterPriceDialog({ open, onClose, ...rest }: { open: boolean; onClose: () => void; library: Library; card: number; printing: number }) {
  return <Dialog open={open} onClose={onClose} title="Enter a price"><PriceForm {...rest} onClose={onClose} /></Dialog>;
}

function PriceForm({ library, card, printing, onClose }: { library: Library; card: number; printing: number; onClose: () => void }) {
  const id = library.cards.id[card]!;
  const full = useQuery(fullCardQuery(id));
  const amount = useAmount({ check: (cents) => (cents > 0 ? undefined : "Enter an amount above 0") });
  const day = useDay({ start: today(), past: true });
  const [place, setPlace] = useState("");
  const change = useChange<Schemas["PricePointIn"], unknown>({
    send: (body, once) => take(api.POST("/api/v1/prices/points", { body, headers: once })),
    refreshes: ["app"],
    onSaved: () => {
      say("Price saved");
      onClose();
    },
  });
  if (!full.data) return <Loading lines={3} label="Loading the printing" />;
  const variant = variantOf(library, printing, full.data);
  if (!variant) return <p>The catalog does not know this printing, so a price has nowhere to go.</p>;
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [amount, day])) return;
    const from = place.trim();
    const isLink = /^https?:\/\/\S+$/i.test(from);
    change.run({
      subject: { kind: "variant", card_id: String(id), variant_id: variant }, source: "manual", currency: "EUR", price: amount.value! / 100, observed_at: day.value!, price_type: "trend",
      ...(isLink && { source_url: from }), ...(from && !isLink && { extra: { note: from } }),
    });
  };
  return (
    <form onSubmit={submit}>
      <p className="small">{printingWords(library, printing)}</p>
      <AmountField label="Price for one copy" {...amount.props} />
      <DateField label="On" {...day.props} />
      <TextField label="Where from, optional" placeholder="Shop or link" value={place} onChange={(event) => setPlace(event.target.value)} />
      <p className="small">Shown as your own price until a source has one.</p>
      <NotSavedNote change={change} />
      <div className="actions">
        <Button onClick={onClose}>Cancel</Button>
        <Button look="main" type="submit" busy={change.busy}>Save price</Button>
      </div>
    </form>
  );
}
