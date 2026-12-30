import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { cardPicture } from "../../data/addresses";
import { useChange } from "../../data/change";
import { useFormStart } from "../../data/formStart";
import { useOpenCollection, collectionName } from "../../data/openCollection";
import type { Library } from "../../data/library";
import { sayDone } from "../../data/undo";
import { Button } from "../../ui/Button";
import { ChangedMeanwhile } from "../../ui/ChangedMeanwhile";
import { RadioList, Select, TextField } from "../../ui/Field";
import { Loading } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row, Thumb } from "../../ui/Row";
import { say } from "../../ui/say";
import { ALL_COLLECTIONS, type BanListInfo, banListQuery, banListsQuery, type CountFrom, NO_STORAGE, type Place, summaryQuery } from "./data";
import type { Cards, Look } from "./deck";
import { FormDialog } from "./DeckDialogs";
import { listName } from "./rules";

const NONE = "";

/** The newest list of a family is meant by the family, so the deck follows the updates. */
const valueOf = (list: BanListInfo): string => (list.newest && !list.own ? list.family : list.name);

export function BanListDialog({ deck, chosen, onChosen, onClose }: { deck: Place; chosen: string; onChosen: (list: string) => void; onClose: () => void }) {
  const { data: lists, error, refetch } = useQuery(banListsQuery);
  const client = useQueryClient();
  const [value, setValue] = useState(chosen);
  const use = useChange({
    send: (banlist: string, once) => take(api.PATCH("/api/v1/decks/{filename}/metadata", { params: { path: { filename: deck.filename }, query: { folder: deck.folder } }, body: { banlist }, headers: once })),
    refreshes: ["decks"],
    onSaved: (saved, banlist) => {
      if (saved?.undo_id) sayDone(client, "Ban list changed", saved);
      onChosen(banlist);
      onClose();
    },
  });
  const fetchLists = useChange({
    send: (_: "all", once) => take(api.POST("/api/v1/banlists/refresh", { headers: once })),
    refreshes: ["decks"],
    onSaved: () => say("The lists are up to date"),
  });
  const known = lists?.some((list) => valueOf(list) === value || list.name === value) || value === NONE;
  return (
    <FormDialog open title="Which ban list?" onClose={onClose} onSubmit={() => use.run(value)} submit="Use this list" busy={use.busy}>
      {error ? <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note> : !lists ? <Loading lines={4} label="Loading the lists" /> : (
        <RadioList
          label="Ban list"
          value={value}
          onChange={setValue}
          options={[
            { value: NONE, label: <>No list{" "}<small>Nothing is checked</small></> },
            ...(known ? [] : [{ value, label: <>{value}{" "}<small>Not on the server any more</small></> }]),
            ...lists.map((list) => ({ value: list.name === value ? list.name : valueOf(list), label: <>{listName(list)}{" "}<small>{about(list)}</small></> })),
          ]}
        />
      )}
      <Button look="quiet" busy={fetchLists.busy} onClick={() => fetchLists.run("all")}>Fetch the latest lists</Button>
      <NotSavedNote change={fetchLists} />
      <NotSavedNote change={use} />
    </FormDialog>
  );
}

function about({ kind, max_points: most, own, unclear, newest }: BanListInfo): string {
  return [
    kind === "points" ? `points instead of limits${most ? `, ${most} at most` : ""}` : "", own ? "your own copy" : newest ? "newest, follows the updates" : "", unclear ?? "",
  ].filter(Boolean).join(", ");
}

const LIMITS = [["Forbidden", "Not allowed"], ["Limited", "1 copy"], ["Semi-Limited", "2 copies"], ["", "3 copies"]] as const;

/** A copy of the list in use, changed for the cards of this deck. */
export function SaveListDialog({ list, cards, look, library, onSaved, onClose }: { list: string; cards: Cards; look: Look; library: Library; onSaved: (name: string) => void; onClose: () => void }) {
  const { data, error: failed } = useQuery(banListQuery(list));
  const { data: lists } = useQuery(banListsQuery);
  const client = useQueryClient();
  const [name, setName] = useState("");
  /** The list that is replaced, as it was when that was asked. */
  const [replace, setReplace] = useState<{ name: string; revision: string | null }>();
  const [error, setError] = useState<string>();
  const [changes, setChanges] = useState<Readonly<Record<string, string>>>({});
  const points = data?.type === "genesys";
  const save = useChange({
    send: ({ to, body }: { to: string; body: { cards: Record<string, string>; type: "genesys" | "classical"; max_points: number; revision: string | null } }, once) =>
      take(api.PUT("/api/v1/banlists/{name}", { params: { path: { name: to } }, body, headers: once })),
    refreshes: ["decks"],
    onSaved: (_, { to }) => {
      onClose();
      onSaved(to);
    },
    onNotSaved: ({ conflict }) => conflict && setReplace(undefined),
  });
  /** Whichever artwork the list names. */
  const keysOf = (id: number) => {
    const card = library.cardOf.get(id);
    return [id, ...(card === undefined ? [] : library.cards.images[card]!)].map(String);
  };
  const entryIn = (all: Readonly<Record<string, string>> | undefined, id: number) => keysOf(id).map((key) => all?.[key]).find((value) => value !== undefined) ?? "";
  const entry = (id: number) => changes[id] ?? entryIn(data?.cards, id);
  const ids = [...new Set([...cards.main, ...cards.extra, ...cards.side].map((passcode) => look(passcode)?.id ?? passcode))];
  const live = data ? Object.fromEntries(ids.map((id) => [`${id}`, entryIn(data.cards, id)])) : {};
  const form = useFormStart(live, { ...live, ...changes }, (put) => setChanges((all) => ({ ...all, ...(put as Record<string, string>) })));
  const submit = async () => {
    if (save.problem?.saved === "unknown") return save.again(); // first it has to be known
    if (!data || !form.isClear()) return;
    const wanted = name.trim();
    if (!wanted) return setError("Give the list a name.");
    let all = lists;
    try {
      all ??= await client.fetchQuery(banListsQuery); // pressed before they were here: only they say if the name is taken
    } catch (problem) {
      return setError(messageOf(problem));
    }
    const old = all.find((one) => one.own && one.name.toLowerCase() === wanted.toLowerCase())?.name;
    if (old !== undefined && replace?.name !== old) {
      try {
        const { revision = null } = await take(api.GET("/api/v1/banlists/{name}", { params: { path: { name: old } } }));
        setReplace({ name: old, revision });
        setError("You have a list with this name. Save again to replace it.");
      } catch (problem) {
        setError(messageOf(problem));
      }
      return;
    }
    // The list that is open here is shown as it is now; any other one has to be as it was when that was asked.
    const revision = old === undefined ? null : old === list ? (data.revision ?? null) : replace!.revision;
    const next = { ...data.cards };
    for (const [id, value] of Object.entries(changes)) {
      for (const key of keysOf(Number(id))) delete next[key];
      if (value !== "" && value !== "0") next[id] = value;
    }
    save.run({ to: old ?? wanted, body: { cards: next, type: points ? "genesys" : "classical", max_points: data.max_points ?? 100, revision } });
  };
  // Without the list to copy there is nothing to save yet, and a press would be lost.
  return (
    <FormDialog open title="Save ban list as" onClose={onClose} onSubmit={() => void submit()} submit="Save list" busy={save.busy} disabled={!data && !failed}>
      <TextField
        label="Name"
        value={name}
        maxLength={80}
        autoComplete="off"
        error={error}
        hint="A copy you can change. The official lists keep updating on their own."
        onChange={(event) => {
          setName(event.target.value);
          setError(undefined);
        }}
      />
      {failed && <Note kind="bad">{messageOf(failed)}</Note>}
      {data && (
        <List label="Cards of this deck">
          {ids.map((id) => {
            const card = look(id)?.name ?? `Card ${id}`;
            const set = (value: string) => setChanges((before) => ({ ...before, [id]: value }));
            return (
              <Row
                key={id}
                before={<Thumb picture={cardPicture(id)} />}
                title={card}
                actions={points
                  ? <input className="decks-points" type="number" min={0} max={100} aria-label={`Points of ${card}`} value={entry(id) || "0"} onChange={(event) => set(event.target.value)} />
                  : (
                    <select className="decks-points" aria-label={`Copies of ${card}`} value={LIMITS.find(([value]) => value.toLowerCase() === entry(id).toLowerCase())?.[0] ?? ""} onChange={(event) => set(event.target.value)}>
                      {LIMITS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                    </select>
                  )}
              />
            );
          })}
        </List>
      )}
      <ChangedMeanwhile form={form} fields={Object.fromEntries(ids.map((id) => [`${id}`, [look(id)?.name ?? `Card ${id}`, (value: string) => value || (points ? "0" : "3 copies")] as const]))} />
      <NotSavedNote change={save} />
    </FormDialog>
  );
}

const EVERYWHERE = "*";

/** Where owned copies are counted: the open collection, one storage of it, or nowhere. */
export function CountDialog({ library, cards, from: chosen, onStorage, onClose }: { library: Library; cards: Cards; from: CountFrom; onStorage: (storage: string | null) => void; onClose: () => void }) {
  const { file, files, choose, countFrom } = useOpenCollection();
  const [collection, setCollection] = useState(chosen.collection ?? "");
  const [place, setPlace] = useState(chosen.storage ?? EVERYWHERE);
  const isFile = collection !== "" && collection !== ALL_COLLECTIONS;
  const here = isFile && collection === chosen.collection;
  const from: CountFrom = { collection: collection || undefined, storage: here && place !== EVERYWHERE ? place : undefined };
  const { data, isPlaceholderData } = useQuery({ ...summaryQuery(cards, from, undefined, null), enabled: collection !== "" });
  const submit = () => {
    if (!isFile) countFrom(collection === "" ? "none" : "all");
    else {
      if (!here) choose(collection);
      onStorage(here && place !== EVERYWHERE ? place : null);
    }
    onClose();
  };
  return (
    <FormDialog open title="Count cards from" onClose={onClose} onSubmit={submit} submit="Use this" busy={false}>
      <Select label="Collection" value={collection} hint={isFile && collection !== file ? "This collection is then open on every page." : undefined} onChange={(event) => setCollection(event.target.value)}>
        <option value="">None, nothing is counted</option>
        {(files?.length ?? 0) > 1 && <option value={ALL_COLLECTIONS}>All collections together</option>}
        {(files ?? []).map((one) => <option key={one} value={one}>{collectionName(one)}</option>)}
      </Select>
      {here && (
        <Select label="Storage" value={place} onChange={(event) => setPlace(event.target.value)}>
          <option value={EVERYWHERE}>Every storage</option>
          <option value={NO_STORAGE}>Only cards without a storage</option>
          {library.storages.map(({ name }) => <option key={name} value={name}>Only {name}</option>)}
        </Select>
      )}
      {collection !== "" && data?.owned && !isPlaceholderData && <Note>With this choice {data.owned.owned} of {data.owned.needed} are owned.</Note>}
    </FormDialog>
  );
}
