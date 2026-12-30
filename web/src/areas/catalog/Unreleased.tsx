import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import { longDate } from "../../data/money";
import { sayDone } from "../../data/undo";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { counted } from "../../ui/Figures";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row } from "../../ui/Row";
import { unreleasedQuery } from "./data";

/** Printings in the card database that are not out yet, and taking them out. */
export function Unreleased() {
  const client = useQueryClient();
  const { data } = useQuery(unreleasedQuery);
  const [open, setOpen] = useState(false);
  const [picked, setPicked] = useState<ReadonlySet<string>>(new Set());
  const remove = useChange({
    send: (body: { variant_ids: string[] }, once) => take(api.POST("/api/v1/db/unreleased/remove", { body, headers: once })),
    refreshes: ["app"],
    onSaved: (saved) => {
      setPicked(new Set());
      sayDone(client, saved ? `${counted(saved.removed, "printing")} removed` : "Removed", saved ?? undefined);
    },
  });
  if (!data || data.length === 0) return null;
  const free = data.filter((one) => !one.in_use);
  const ids = free.map(({ variant_id }) => variant_id).filter((id) => picked.has(id));
  const isAll = ids.length === free.length;
  return (
    <>
      <Note action={<Button small onClick={() => setOpen(true)}>Look</Button>}>Not released yet: {counted(data.length, "printing")}</Note>
      <Dialog open={open} onClose={() => setOpen(false)} title="Not released yet" wide>
        <div className="catalog-form">
          <p className="small">A removed printing comes back on its release day. Printings in use stay.</p>
          <NotSavedNote change={remove} />
          {free.length > 0 && (
            <div className="catalog-actions">
              <Button small look="quiet" onClick={() => setPicked(new Set(isAll ? [] : free.map(({ variant_id }) => variant_id)))}>{isAll ? "Select none" : `Select all ${free.length.toLocaleString("en-US")}`}</Button>
              <Button small busy={remove.busy} disabled={ids.length === 0} onClick={() => remove.run({ variant_ids: ids })}>Remove</Button>
            </div>
          )}
          <div className="catalog-deletions">
            <List label="Not released yet">
              {data.slice(0, SHOWN).map((one) => (
                <Row
                  key={`${one.card_id}-${one.variant_id}`}
                  title={one.name}
                  detail={[one.in_use && "in use", one.set_code, one.set_rarity, longDate(one.released)].filter(Boolean).join(" · ")}
                  select={one.in_use ? undefined : { name: `${one.name}, ${one.set_code}`, checked: picked.has(one.variant_id), onChange: (isOn) => setPicked(new Set(isOn ? [...picked, one.variant_id] : [...picked].filter((other) => other !== one.variant_id))) }}
                />
              ))}
            </List>
            {data.length > SHOWN && <p className="small">The first {SHOWN} are shown.</p>}
          </div>
        </div>
      </Dialog>
    </>
  );
}

/** As in the lists beside it: the window scrolls by itself. */
const SHOWN = 300;
