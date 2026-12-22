import "./SetWindows.css";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import { api, take } from "../api/client";
import { ApiError, messageOf } from "../api/errors";
import type { components } from "../api/schema";
import { useChange } from "../data/change";
import type { CardSet } from "../data/library";
import { dayOfSet } from "../data/query/sets";
import { sayDone } from "../data/undo";
import { Button } from "./Button";
import { Dialog } from "./Dialog";
import { DateField, TextField } from "./Field";
import { counted } from "./Figures";
import { LoadingRows } from "./Loading";
import { Note } from "./Note";
import { NotSavedNote } from "./NotSavedNote";
import { type ChosenPicture, PictureChoice } from "./PictureChoice";
import { List, Row } from "./Row";
import { fieldsReady } from "./useField";
import { useDay } from "./useReadField";

export type SetTask = "data" | "picture" | "check";
export interface SetRenamed {
  code: string;
  name: string;
}
interface Props {
  set: CardSet;
  onClose: () => void;
  /** It has another name now; a page whose address has the name goes along. */
  onRenamed?: (set: SetRenamed) => void;
}
const TITLES: Record<SetTask, string> = { data: "Correct set data", picture: "Change set picture", check: "Check for updates" };

/** What can be done with one set, also from its page. */
export function SetWindow({ task, ...rest }: Props & { task: SetTask | undefined }) {
  return (
    <Dialog open={task !== undefined} onClose={rest.onClose} title={task ? TITLES[task] : ""} wide={task === "check"}>
      {task === "data" && <DataForm {...rest} />}
      {task === "picture" && <PictureForm {...rest} />}
      {task === "check" && <Check {...rest} />}
    </Dialog>
  );
}

function DataForm({ set, onClose, onRenamed }: Props) {
  const client = useQueryClient();
  const [name, setName] = useState(set.name);
  const [checked, setChecked] = useState(false);
  const before = dayOfSet(set);
  const day = useDay({ optional: true, start: before ?? undefined });
  const typed = name.trim().replace(/\s+/g, " ");
  const save = useChange({
    send: (body: { name?: string; date?: string | null }, once) => take(api.PATCH("/api/v1/db/sets/{prefix}", { params: { path: { prefix: set.code } }, body: { set_name: set.name, ...body }, headers: once })),
    refreshes: ["app"],
    onSaved: (saved, body) => {
      sayDone(client, `${body.name ?? set.name} saved`, { undo_id: saved?.undo_id ?? null });
      onClose();
      if (body.name !== undefined) onRenamed?.({ code: set.code, name: body.name });
    },
  });
  const { error } = save.problem ?? {};
  const taken = error instanceof ApiError && error.field === "name" ? error.message : undefined;
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setChecked(true);
    if (!typed || !fieldsReady(event.currentTarget, [day])) return;
    const next = { ...(typed !== set.name && { name: typed }), ...(day.value !== before && { date: day.value }) };
    if (Object.keys(next).length === 0) onClose();
    else save.run(next);
  };
  return (
    <form className="set-form" onSubmit={submit} noValidate>
      <TextField label="Name" autoComplete="off" value={name} error={checked && !typed ? "Enter a name." : taken} onChange={({ target }) => setName(target.value)} />
      <DateField label="Release date" {...day.props} />
      {!taken && <NotSavedNote change={save} />}
      <div className="actions">
        <Button onClick={onClose}>Cancel</Button>
        <Button look="main" type="submit" busy={save.busy}>Save</Button>
      </div>
    </form>
  );
}

function PictureForm({ set, onClose }: Props) {
  const client = useQueryClient();
  const [picture, setPicture] = useState<ChosenPicture>();
  const [checked, setChecked] = useState(false);
  const save = useChange({
    send: ({ file, link }: ChosenPicture, once) => {
      const body = new FormData();
      body.set("set_name", set.name);
      if (file) body.set("file", file);
      if (link) body.set("link", link);
      return take(api.POST("/api/v1/db/sets/{prefix}/picture", { params: { path: { prefix: set.code } }, body: body as never, headers: once }));
    },
    refreshes: ["app"],
    onSaved: (saved) => {
      sayDone(client, `${set.name} has a new picture`, { undo_id: saved?.undo_id ?? null });
      onClose();
    },
  });
  const { error } = save.problem ?? {};
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setChecked(true);
    if (picture) save.run(picture);
  };
  return (
    <form className="set-form" onSubmit={submit} noValidate>
      <PictureChoice onChange={setPicture} checked={checked} onFrom={() => setChecked(false)} linkProblem={error instanceof ApiError && error.field === "link" ? error.message : undefined} />
      <NotSavedNote change={save} />
      <div className="actions">
        <Button onClick={onClose}>Cancel</Button>
        <Button look="main" type="submit" busy={save.busy}>Save</Button>
      </div>
    </form>
  );
}

/** Asks Yugipedia at once: that is what the menu says. */
function Check({ set, onClose }: Props) {
  const url = `https://yugipedia.com/wiki/${encodeURIComponent(set.sourceName.replaceAll(" ", "_"))}`;
  const { data, error, refetch, isFetching } = useQuery({
    queryKey: ["app", "set-check", set.id, set.name],
    queryFn: ({ signal }) => take(api.POST("/api/v1/db/import/set/preview", { body: { url }, signal })),
    staleTime: 0, gcTime: 0, retry: false,
  });
  if (error && !data) {
    return (
      <div className="set-form">
        <Note kind="bad">{messageOf(error)}</Note>
        <div className="actions"><Button onClick={onClose}>Close</Button><Button look="main" busy={isFetching} onClick={() => void refetch()}>Try again</Button></div>
      </div>
    );
  }
  return data ? <div className="set-form"><SetFound url={url} set={data} into={set} onClose={onClose} /></div> : <LoadingRows count={3} label="Asking Yugipedia" />;
}

/** What a page of Yugipedia has that the card database lacks. `into`: the set here that gets it, whatever the page calls it. */
export function SetFound({ url, set, into, onClose }: { url: string; set: components["schemas"]["SetPreview"]; into?: CardSet; onClose: () => void }) {
  const client = useQueryClient();
  const name = into?.name ?? set.name;
  const fresh = set.cards.filter(({ is_known }) => !is_known);
  const cards = new Set(fresh.filter(({ is_new_card }) => is_new_card).map((one) => one.name)).size;
  const add = useChange({
    send: (_: null, once) => take(api.POST("/api/v1/db/import/set", { body: { url, set_name: into?.name ?? null }, headers: once })),
    refreshes: ["app"],
    onSaved: (saved) => {
      sayDone(client, into ? `${counted(fresh.length, "printing")} added to ${name}` : `${name} added`, { undo_id: saved?.undo_id ?? null });
      onClose();
    },
  });
  return (
    <>
      <div>
        <h3>{name}</h3>
        <p className="small">{[set.code, set.date, `${counted(fresh.length, "printing")} to add`, cards > 0 && `${counted(cards, "card")} new`].filter(Boolean).join(" · ")}</p>
      </div>
      {fresh.length === 0 ? <p>{set.cards.length === 0 ? "This page lists no cards." : "The card database has all of it already."}</p> : (
        <div className="set-new">
          <List label="New printings">{fresh.map(({ set_code, name: card, set_rarity, is_new_card }, at) => <Row key={`${set_code}${at}`} title={card} detail={`${set_code}, ${set_rarity}`} state={is_new_card ? "new" : undefined} />)}</List>
        </div>
      )}
      {fresh.length > 0 && set.released === "announced" && <Note kind="warn">This set is not released yet. Its cards and rarities may still change, and you would have to correct them by hand.</Note>}
      <NotSavedNote change={add} />
      <div className="actions">
        <Button onClick={onClose}>{fresh.length === 0 ? "Close" : "Cancel"}</Button>
        {fresh.length > 0 && <Button look="main" busy={add.busy} onClick={() => add.run(null)}>Add {counted(fresh.length, "printing")}</Button>}
      </div>
    </>
  );
}
