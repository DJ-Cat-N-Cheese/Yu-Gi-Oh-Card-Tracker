import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import type { components } from "../../api/schema";
import { cardPicture } from "../../data/addresses";
import { useChange } from "../../data/change";
import { today } from "../../data/money";
import { sayWithUndo } from "../../data/undo";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { TextField } from "../../ui/Field";
import { LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row, Thumb } from "../../ui/Row";
import { banCounts, linesOfBans } from "./changes";
import { banListsQuery } from "./data";
import { sentence } from "./words";

type Refused = components["schemas"]["WaitingBanList"];

/** Downloads that looked wrong. The old list stays; the owner can look at the new one and use it all the same. */
export function RefusedBanLists() {
  const waiting = useQuery(banListsQuery).data?.waiting ?? [];
  const [open, setOpen] = useState<Refused>();
  return (
    <>
      {waiting.map((one) => (
        <Note key={one.id} kind="warn" action={<Button small onClick={() => setOpen(one)}>Look</Button>}>
          <b>{one.family} ban list not taken over:</b> {one.problem}. It is asked for again by itself.
        </Note>
      ))}
      <Dialog open={open !== undefined} onClose={() => setOpen(undefined)} title={open ? `${open.family} ban list` : ""} wide>
        {open && <Look list={open} onDone={() => setOpen(undefined)} />}
      </Dialog>
    </>
  );
}

function Look({ list, onDone }: { list: Refused; onDone: () => void }) {
  const client = useQueryClient();
  const [date, setDate] = useState("");
  const { data, error } = useQuery({
    queryKey: ["updates", "ban-lists", list.id, list.seen],
    queryFn: ({ signal }) => take(api.GET("/api/v1/updates/ban-lists/{list_id}", { params: { path: { list_id: list.id }, query: { limit: 1000 } }, signal })),
  });
  const use = useChange({
    send: (day: string, once) => take(api.POST("/api/v1/updates/ban-lists/{list_id}/take-over", { params: { path: { list_id: list.id } }, body: { date: day || null }, headers: once })),
    refreshes: ["updates", "app", "decks"],
    onSaved: (output) => {
      if (output) sayWithUndo(client, `${list.family} ban list taken over`, ["updates", "app", "decks"], (once) => take(api.POST("/api/v1/updates/ban-lists/{list_id}/undo", { params: { path: { list_id: output.undo_id } }, headers: once })));
      onDone();
    },
  });
  return (
    <>
      <NotSavedNote change={use} />
      <p>{sentence(list.problem)}. {banCounts(list)}.</p>
      {list.needs_date && <TextField label="Valid from" type="date" value={date} min={list.newest ?? undefined} max={list.newest && list.newest > today() ? list.newest : today()} onChange={({ target }) => setDate(target.value)} />}
      <div className="updates-by-hand-line">
        <Button small busy={use.busy} disabled={list.needs_date && !date} onClick={() => use.run(date)}>Use this list</Button>
        <span className="small">Only if it is right.</span>
      </div>
      {error && !data ? <Note kind="bad">{messageOf(error)}</Note> : !data ? <LoadingRows count={4} /> : (
        <List label="Changes">
          {linesOfBans(data.items).map(({ key, card, name, before, after }) => (
            <Row key={key} before={<Thumb picture={cardPicture(card)} />} title={name} detail={<span><span className="updates-changes-before">{before}</span> → {after}</span>} />
          ))}
        </List>
      )}
    </>
  );
}
