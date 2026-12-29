import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useEffectEvent, useId, useState } from "react";
import { useNavigate } from "react-router";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import type { components } from "../../api/schema";
import { type Once, useChange } from "../../data/change";
import { useFormStart } from "../../data/formStart";
import { Button } from "../../ui/Button";
import { ChangedMeanwhile } from "../../ui/ChangedMeanwhile";
import { Dialog } from "../../ui/Dialog";
import { Select, TextArea, TextField } from "../../ui/Field";
import { FileDrop } from "../../ui/FileDrop";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Note } from "../../ui/Note";
import { List, Row } from "../../ui/Row";
import { rememberDone, sayDone } from "../../data/undo";
import { say } from "../../ui/say";
import { Segmented } from "../../ui/Segmented";
import { cardsCounted, type CountFrom, type Deck, deckAddress, deckName, decksCounted, type DeckSource, folderName, foldersQuery, importPreviewQuery, otherPlaces, type Place } from "./data";
import { flatFolders, NO_FOLDER } from "./deckList";
import { rememberOwn } from "./ownChanges";
import { CatalogPicture } from "../../ui/CatalogPicture";

type Preview = components["schemas"]["DeckImportPreview"];

interface FormDialogProps {
  open: boolean;
  title: string;
  onClose: () => void;
  onSubmit: () => void;
  submit: string;
  busy: boolean;
  /** Off while it cannot save. */
  disabled?: boolean;
  danger?: boolean;
  children: ReactNode;
}

/** A dialog that is sent with Enter as well as with its button. */
export function FormDialog({ open, title, onClose, onSubmit, submit, busy, disabled, danger = false, children }: FormDialogProps) {
  const id = useId();
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={title}
      actions={
        <>
          <Button look="quiet" onClick={onClose}>Cancel</Button>
          <Button look={danger ? "confirm" : "main"} type="submit" form={id} busy={busy} disabled={disabled}>{submit}</Button>
        </>
      }
    >
      <form
        id={id}
        className="decks-form"
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          onSubmit();
        }}
      >
        {children}
      </form>
    </Dialog>
  );
}

export function FolderSelect({ value, onChange, label = "Folder", without }: { value: string; onChange: (folder: string) => void; label?: string; without?: (path: string) => boolean }) {
  const { data } = useQuery(foldersQuery);
  const paths = flatFolders(data ?? []).map(({ path }) => path);
  if (!paths.includes(NO_FOLDER)) paths.unshift(NO_FOLDER);
  if (!paths.includes(value)) paths.push(value);
  return (
    <Select label={label} value={value} onChange={(event) => onChange(event.target.value)}>
      {paths.filter((path) => !without?.(path)).map((path) => <option key={path} value={path}>{folderName(path)}</option>)}
    </Select>
  );
}

const LINK = /^https:\/\/(www\.)?ygoprodeck\.com\/deck\//i;
type From = "empty" | "file" | "link";

/** `from`: which of the three ways is open first. */
export function NewDeckDialog({ from, folder, onClose }: { from: From | undefined; folder: string; onClose: () => void }) {
  const [shown, setShown] = useState<From>(from ?? "empty");
  const [opened, setOpened] = useState(from);
  if (from !== opened) {
    setOpened(from);
    if (from) setShown(from);
  }
  return from ? <NewDeck key={shown} from={shown} folder={folder} onFrom={setShown} onClose={onClose} /> : null;
}

function NewDeck({ from, folder: first, onFrom, onClose }: { from: From; folder: string; onFrom: (from: From) => void; onClose: () => void }) {
  const client = useQueryClient();
  const go = useNavigate();
  const [folder, setFolder] = useState(first);
  const [name, setName] = useState("");
  const [link, setLink] = useState("");
  const [error, setError] = useState<string>();
  const [source, setSource] = useState<DeckSource>();
  const [reading, setReading] = useState(false);
  /** "Import" was pressed before it was known what is in the file. It is done as soon as that is known. */
  const [wanted, setWanted] = useState(false);
  const [clash, setClash] = useState<"keep" | "replace">("keep");
  const preview = useQuery({ ...importPreviewQuery(source ?? { url: "" }, folder), enabled: source !== undefined });
  const found = source && preview.data;

  const opened = (deck: Pick<Deck, "folder" | "filename"> | undefined) => {
    onClose();
    if (deck) void go(deckAddress(deck));
  };
  const create = useChange({
    send: (body: { name: string; folder: string }, once) => take(api.POST("/api/v1/decks", { body: { ...body, main: [], extra: [], side: [] }, headers: once })),
    refreshes: ["decks"],
    onSaved: (deck) => {
      if (deck?.undo_id) rememberDone(client, [deck.undo_id]);
      opened(deck);
    },
  });
  const bring = useChange({
    send: (body: DeckSource & { folder: string; keep_both: boolean; overwrite: boolean }, once) => take(api.POST("/api/v1/decks/import", { body, headers: once })) as Promise<Deck>,
    refreshes: ["decks"],
    onSaved: (deck, { overwrite }) => {
      if (deck?.undo_id) rememberOwn(deck.undo_id);
      if (deck) sayDone(client, `${deckName(deck.filename)} ${overwrite ? "replaced" : "imported"}`, deck);
      opened(deck);
    },
    onNotSaved: () => setWanted(false),
  });

  const read = async ([file]: File[]) => {
    if (!file) return;
    setError(undefined);
    setSource(undefined);
    if (file.size > 1_000_000) return setError("This file is too large for a deck.");
    setReading(true);
    try {
      setSource({ ydk: await file.text(), name: deckName(file.name.replace(/\.txt$/i, "")) });
    } catch {
      setError("This file cannot be read.");
      setWanted(false);
    }
    setReading(false);
  };
  const bringIt = () => {
    if (source && found) bring.run({ ...source, folder, keep_both: found.exists && clash === "keep", overwrite: found.exists && clash === "replace" });
  };
  if (wanted && (preview.isError || found?.exists)) setWanted(false); // it cannot be read, or there is a question first
  const goOn = useEffectEvent(bringIt);
  const isReady = wanted && found !== undefined && !found.exists;
  useEffect(() => {
    if (isReady) goOn();
  }, [isReady]);
  const submit = () => {
    if (from === "empty") {
      if (!name.trim()) setError("Give the deck a name.");
      else create.run({ name: name.trim(), folder });
    } else if (found) bringIt();
    else if (preview.isError) void preview.refetch();
    else if (from === "file") {
      if (source || reading) setWanted(true);
      else setError("Choose a deck file first.");
    } else if (!LINK.test(link.trim())) setError("Paste a link that starts with https://ygoprodeck.com/deck/");
    else setSource({ url: link.trim() });
  };
  return (
    <FormDialog
      open
      title={from === "empty" ? "New deck" : from === "file" ? "Import a deck file" : "Import from a link"}
      onClose={onClose}
      onSubmit={submit}
      submit={from === "empty" ? "Create" : found || from === "file" ? "Import" : "Look it up"}
      busy={create.busy || bring.busy || wanted || (from === "link" && preview.isFetching && !found)}
    >
      <Segmented label="Start with" value={from} onChange={onFrom} options={[{ value: "empty", label: "Empty" }, { value: "file", label: "File" }, { value: "link", label: "Link" }]} />
      {from === "empty" && (
        <TextField
          label="Name"
          value={name}
          maxLength={120}
          autoComplete="off"
          error={error}
          onChange={(event) => {
            setName(event.target.value);
            setError(undefined);
          }}
        />
      )}
      {from === "file" && <FileDrop label={source && "name" in source ? `${source.name}.ydk` : "Choose a .ydk file"} hint="Or drop it here" accept=".ydk,.txt" onFiles={(files) => void read(files)} />}
      {from === "link" && (
        <TextField
          label="Link to the deck"
          type="url"
          inputMode="url"
          placeholder="https://ygoprodeck.com/deck/"
          value={link}
          error={error}
          hint="A deck page on ygoprodeck.com."
          onChange={(event) => {
            setLink(event.target.value);
            setError(undefined);
            setSource(undefined);
          }}
        />
      )}
      <FolderSelect value={folder} onChange={setFolder} />
      {from !== "empty" && (
        <div className="decks-look" role="status">
          {from === "file" && error ? <Note kind="bad">{error}</Note>
            : preview.isError && source ? <Note kind="bad">{messageOf(preview.error)}</Note>
              : found ? <Found preview={found} clash={clash} onClash={setClash} />
                : <p className="hint">{source || reading ? "Looking at the deck" : "You see what is in it before it is saved."}</p>}
        </div>
      )}
      <NotSavedNote change={from === "empty" ? create : bring} />
    </FormDialog>
  );
}

function Found({ preview, clash, onClash }: { preview: Preview; clash: "keep" | "replace"; onClash: (clash: "keep" | "replace") => void }) {
  const { main = [], extra = [], side = [], total, known, exists } = preview;
  return (
    <>
      <p className="hint">
        <b>{preview.name}</b>: {main.length} main, {extra.length} extra, {side.length} side. {known} of {cardsCounted(total)} known.
      </p>
      {exists && (
        <>
          <p>A deck named <b>{preview.name}</b> exists.</p>
          <Segmented label="What to do" value={clash} onChange={onClash} options={[{ value: "keep", label: "Keep both" }, { value: "replace", label: "Replace" }]} />
          <p className="hint">{clash === "keep" ? `The new one is called ${preview.free_name}.` : "Undo brings the old one back, also later from History."}</p>
        </>
      )}
    </>
  );
}

const at = ({ folder, filename }: Place) => ({ path: { filename }, query: { folder } });

export function RenameDeckDialog({ deck, onClose, onRenamed }: { deck: Place; onClose: () => void; onRenamed?: ((to: Place) => void) | undefined }) {
  const client = useQueryClient();
  const [name, setName] = useState(deckName(deck.filename));
  const [error, setError] = useState<string>();
  const rename = useChange({
    send: (new_name: string, once) => take(api.POST("/api/v1/decks/{filename}/rename", { params: at(deck), body: { new_name }, headers: once })),
    refreshes: ["decks"],
    onSaved: (renamed, to) => {
      onClose();
      const now = renamed ?? { folder: deck.folder, filename: `${to}.ydk` };
      otherPlaces.remember(deck, now);
      sayDone(client, `Renamed to ${deckName(now.filename)}`, renamed);
      onRenamed?.(now);
    },
  });
  const submit = () => {
    const next = name.trim();
    if (!next) setError("Give the deck a name.");
    else if (next === deckName(deck.filename)) onClose();
    else rename.run(next);
  };
  return (
    <FormDialog open title="Rename" onClose={onClose} onSubmit={submit} submit="Rename" busy={rename.busy}>
      <TextField
        label="Name"
        value={name}
        maxLength={120}
        autoComplete="off"
        error={error}
        onChange={(event) => {
          setName(event.target.value);
          setError(undefined);
        }}
      />
      <NotSavedNote change={rename} />
    </FormDialog>
  );
}

const moveDecks = ({ places, to }: { places: readonly Place[]; to: string }, once: Once) =>
  take(api.POST("/api/v1/decks/bulk-move", { body: { decks: places.map(({ folder, filename }) => ({ folder, filename })), destination_folder: to }, headers: once }));

/** One deck or several. */
export function MoveDecksDialog({ decks, onClose, onMoved }: { decks: readonly Place[]; onClose: () => void; onMoved?: ((to: string) => void) | undefined }) {
  const client = useQueryClient();
  const only = decks.length === 1 ? decks[0] : undefined;
  const shared = decks.every((one) => one.folder === decks[0]?.folder) ? decks[0]?.folder : undefined; // where all of them are
  const { data: folders } = useQuery(foldersQuery);
  const [chosen, setFolder] = useState<string>();
  // Without a choice: out of the folders, or for decks that are there, into the first one.
  const folder = chosen ?? (shared !== NO_FOLDER ? NO_FOLDER : flatFolders(folders ?? []).find(({ path }) => path !== NO_FOLDER)?.path);
  const move = useChange({
    send: moveDecks,
    refreshes: ["decks"],
    onSaved: (result, { places, to }) => {
      const failed = new Set(result?.errors.map(({ folder: from, filename }) => `${from}/${filename}`));
      const moved = places.filter((place) => !failed.has(`${place.folder}/${place.filename}`) && place.folder !== to);
      onClose();
      if (result && result.errors.length > 0) say(failedText(result.errors, "moved"), { bad: true });
      if (moved.length > 0) {
        for (const place of moved) otherPlaces.remember(place, { folder: to, filename: place.filename });
        sayDone(client, `${moved.length === 1 ? deckName(moved[0]!.filename) : decksCounted(moved.length)} moved to ${folderName(to)}`, result);
        onMoved?.(to);
      }
      void client.invalidateQueries({ queryKey: foldersQuery.queryKey });
    },
  });
  return (
    <FormDialog open title="Move" onClose={onClose} onSubmit={() => (folder === undefined ? onClose() : move.run({ places: decks.filter((one) => one.folder !== folder), to: folder }))} submit="Move" busy={move.busy}>
      <p>Move <b>{only ? deckName(only.filename) : decksCounted(decks.length)}</b> to</p>
      {folder === undefined ? <p>There is no other folder yet.</p> : <FolderSelect value={folder} onChange={setFolder} without={(path) => path === shared} />}
      <NotSavedNote change={move} />
    </FormDialog>
  );
}

export const failedText = (errors: readonly { filename: string; error: string }[], done: string): string =>
  `${errors.map(({ filename }) => deckName(filename)).join(", ")} not ${done}. ${errors[0]!.error.replace(/\.$/, "")}.`;

export interface Details {
  cover: number | null;
  /** The artworks of the deck, each once. */
  covers: readonly { image: number; name: string }[];
  tags: readonly string[];
  format: string;
  notes: string;
}
const FIRST_COVERS = 8;
/** The details as the server names them. */
interface Seen {
  cover_card_id: number | null;
  tags: string[];
  format_label: string;
  notes: string;
}
const seen = ({ cover, tags, format, notes }: Omit<Details, "covers">): Seen => ({ cover_card_id: cover, tags: [...tags], format_label: format, notes });

export function DetailsDialog({ deck, details, known, onClose }: { deck: Place; details: Details; known: readonly string[]; onClose: () => void }) {
  const [{ cover, tags, format, notes }, set] = useState(details);
  const [all, setAll] = useState(false);
  const [tag, setTag] = useState("");
  const listId = useId();
  const client = useQueryClient();
  const form = useFormStart(seen(details), seen({ cover, tags, format, notes }), ({ cover_card_id: other, tags: joined, format_label: label, notes: text }) =>
    set((before) => ({ ...before, ...(other !== undefined && { cover: other }), ...(joined && { tags: joined }), ...(label !== undefined && { format: label }), ...(text !== undefined && { notes: text }) })));
  const save = useChange({
    send: (body: Partial<Seen> & { expected: Partial<Seen> }, once) =>
      take(api.PATCH("/api/v1/decks/{filename}/metadata", { params: at(deck), body, headers: once })),
    refreshes: ["decks"],
    onSaved: (saved) => {
      onClose();
      if (saved?.undo_id) sayDone(client, `${deckName(deck.filename)} changed`, saved);
    },
  });
  const has = (one: string) => tags.some((other) => other.toLowerCase() === one.toLowerCase());
  const withTag = () => (tag.trim() && !has(tag.trim()) ? [...tags, tag.trim()] : [...tags]);
  const submit = () => {
    if (save.problem?.saved === "unknown") return save.again(); // first it has to be known
    if (!form.isClear()) return;
    const now: Seen = { cover_card_id: cover, tags: withTag(), format_label: format.trim(), notes };
    const changed = form.changed.concat(tag.trim() && !form.changed.includes("tags") ? "tags" : []);
    const only = (values: Seen): Partial<Seen> => Object.fromEntries(changed.map((key) => [key, values[key]]));
    if (changed.length === 0) onClose();
    else save.run({ ...only(now), expected: only(form.live) });
  };
  const addTag = () => {
    set((before) => ({ ...before, tags: withTag() }));
    setTag("");
  };
  return (
    <FormDialog open title="Tags, cover, notes" onClose={onClose} onSubmit={submit} submit="Save" busy={save.busy}>
      <fieldset className="decks-covers">
        <legend>Cover</legend>
        <button type="button" className="decks-cover decks-cover--auto" aria-pressed={cover === null} onClick={() => set((before) => ({ ...before, cover: null }))}>Automatic</button>
        {(all ? details.covers : details.covers.slice(0, FIRST_COVERS)).map(({ image, name }) => (
          <button key={image} type="button" className="decks-cover" aria-label={name} data-tip={name} aria-pressed={cover === image} onClick={() => set((before) => ({ ...before, cover: image }))}>
            <CatalogPicture image={image} loading="lazy" />
          </button>
        ))}
        {!all && details.covers.length > FIRST_COVERS && <Button look="quiet" small onClick={() => setAll(true)}>More</Button>}
      </fieldset>
      <div className="decks-tags">
        {tags.map((one) => (
          <span key={one} className="chipset">
            <span className="decks-tag">{one}</span>
            <button type="button" aria-label={`Remove tag ${one}`} onClick={() => set((before) => ({ ...before, tags: before.tags.filter((other) => other !== one) }))}>×</button>
          </span>
        ))}
      </div>
      <div className="decks-line">
        <TextField
          label="New tag"
          value={tag}
          list={listId}
          maxLength={40}
          onChange={(event) => setTag(event.target.value)}
          onKeyDown={(event) => {
            if (event.key !== "Enter" || !tag.trim()) return;
            event.preventDefault();
            addTag();
          }}
        />
        <Button disabled={!tag.trim()} onClick={addTag}>Add</Button>
        <datalist id={listId}>{known.filter((one) => !has(one)).map((one) => <option key={one} value={one}>{one}</option>)}</datalist>
      </div>
      <TextField label="Format, your own label" value={format} maxLength={100} hint="For example TCG, OCG, Edison or Genesys. Only a label, it does not change the ban list." onChange={(event) => set((before) => ({ ...before, format: event.target.value }))} />
      <TextArea label="Notes" rows={3} value={notes} maxLength={20000} onChange={(event) => set((before) => ({ ...before, notes: event.target.value }))} />
      <ChangedMeanwhile
        form={form}
        fields={{ cover_card_id: ["Cover", (image) => (image === null ? "Automatic" : (details.covers.find((one) => one.image === image)?.name ?? `Card ${image}`))], tags: ["Tags"], format_label: ["Format"], notes: ["Notes"] }}
      />
      <NotSavedNote change={save} />
    </FormDialog>
  );
}

const FORMATS = [
  { format: "cardmarket", title: "Cardmarket wants list", detail: "Text to paste", extension: "txt" },
  { format: "ydk", title: ".ydk", detail: "For other deck tools", extension: "ydk" },
  { format: "csv", title: "CSV", detail: "For a spreadsheet", extension: "csv" },
  { format: "json", title: "JSON", detail: "For scripts", extension: "json" },
] as const;

export function ExportDialog({ deck, total, missing, count, onClose }: { deck: Place; total: number; missing: number | undefined; count: CountFrom; onClose: () => void }) {
  const [scope, setScope] = useState<"full" | "missing">("full");
  const [text, setText] = useState<string>();
  const address = (format: string) =>
    `/api/v1/decks/${encodeURIComponent(deck.filename)}/export?${new URLSearchParams({
      folder: deck.folder, format, scope, ...(scope === "missing" && count.collection && { collection: count.collection, ...(count.storage && { storage: count.storage }) }),
    })}`;
  const get = async (format: (typeof FORMATS)[number]) => {
    setText(undefined);
    try {
      const answer = await fetch(address(format.format), { credentials: "same-origin" });
      if (!answer.ok) throw new Error();
      if (format.format !== "cardmarket") return void saveFile(await answer.blob(), `${deckName(deck.filename)}${scope === "missing" ? " missing" : ""}.${format.extension}`);
      const list = await answer.text();
      // Browsers allow the clipboard only with https or on this computer.
      if (!navigator.clipboard) return setText(list);
      await navigator.clipboard.writeText(list).then(() => say("Copied"), () => setText(list));
    } catch {
      say("The deck could not be exported", { bad: true, action: { label: "Try again", run: () => void get(format) } });
    }
  };
  return (
    <Dialog open onClose={onClose} title="Export">
      {missing !== undefined && missing > 0 && (
        <Segmented label="Which cards" value={scope} onChange={setScope} options={[{ value: "full", label: `Whole deck, ${total}` }, { value: "missing", label: `Missing cards, ${missing}` }]} />
      )}
      <List label="Formats">
        {FORMATS.map((format) => (
          <Row
            key={format.format}
            title={format.title}
            detail={format.detail}
            actions={<Button look="quiet" small aria-label={`${format.format === "cardmarket" ? "Copy" : "Save"} ${format.title}`} onClick={() => void get(format)}>{format.format === "cardmarket" ? "Copy" : "Save"}</Button>}
          />
        ))}
      </List>
      {text !== undefined && <TextArea label="Select and copy" readOnly rows={8} value={text} onFocus={(event) => event.currentTarget.select()} />}
    </Dialog>
  );
}

function saveFile(content: Blob, name: string): void {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(content);
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10_000);
}
