import { useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import { api, take } from "../../api/client";
import { storagePhoto } from "../../data/addresses";
import { type CollectionChange, takeChange, useCollectionChange } from "../../data/collectionChange";
import type { Storage } from "../../data/storages";
import { fold } from "../../data/text";
import { sayDone } from "../../data/undo";
import { Button, IconButton } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { SortableList } from "../../ui/dnd/Sortable";
import { TextField } from "../../ui/Field";
import { FileDrop } from "../../ui/FileDrop";
import { Icon } from "../../ui/Icon";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Segmented } from "../../ui/Segmented";
import { fieldsReady, useField } from "../../ui/useField";
import { BINDER, binderOf } from "./layout";

const FORM = "storage-form";
type Layout = "none" | "binder" | "box";
interface Section {
  id: string;
  name: string;
  /** Its name until now; undefined for a new one. */
  was?: string;
}
interface Edited {
  storage: Storage | undefined;
  body: {
    name: string;
    type: string;
    description: string;
    layout_type: Layout;
    pages: number | null;
    rows: number | null;
    cols: number | null;
    dividers: string[];
  };
  renamed: Record<string, string | null>;
  /** Null takes the present one away. */
  photo: File | null | undefined;
}

interface StorageDialogProps {
  open: boolean;
  onClose: () => void;
  file: string;
  /** Undefined for a new one. */
  storage?: Storage | undefined;
  /** The name of a new one that copies already have. */
  start?: string;
  /** Those that there are already. */
  names: readonly string[];
  /** Section names at its cards that the storage itself does not list. */
  sections?: readonly string[];
  onSaved?: (name: string) => void;
}

export function StorageDialog({ open, onClose, storage, ...rest }: StorageDialogProps) {
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={storage ? `Edit ${storage.name}` : "New storage"}
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={FORM}>{storage ? "Save" : "Create"}</Button></>}
    >
      <StorageForm storage={storage} onClose={onClose} {...rest} />
    </Dialog>
  );
}

const whole = (most: number) => (text: string) => (/^\d+$/.test(text.trim()) && Number(text) >= 1 && Number(text) <= most ? undefined : `Enter a number from 1 to ${most}`);
let made = 0;
const newId = () => `section-${made++}`;

function StorageForm({ storage: now, start = "", file, names, sections: used = [], onClose, onSaved }: Omit<StorageDialogProps, "open">) {
  const client = useQueryClient();
  const [storage] = useState(now); // what the form started with
  const name = useField(storage?.name ?? start, (text) => {
    if (text.trim() === "") return "Enter a name";
    if (/[/\\]/.test(text)) return "Use a name without / and \\";
    return names.some((one) => one !== storage?.name && fold(one) === fold(text)) ? "There is a storage with this name" : undefined;
  });
  const [type, setType] = useState(storage?.type ?? "Box");
  const [description, setDescription] = useState(storage?.description ?? "");
  const [layout, setLayout] = useState<Layout>(storage?.layout_type ?? (used.length > 0 ? "box" : "none"));
  const binder = binderOf(storage) ?? BINDER;
  const pages = useField(`${storage?.pages ?? binder.pages}`, whole(1000));
  const rows = useField(`${storage?.rows ?? binder.rows}`, whole(20));
  const cols = useField(`${storage?.cols ?? binder.cols}`, whole(20));
  const [sections, setSections] = useState<Section[]>(() => [...new Set([...(storage?.dividers ?? []), ...used])].map((one) => ({ id: newId(), name: one, was: one })));
  const [photo, setPhoto] = useState<File | null>();
  const done = (saved: CollectionChange | undefined, of: string) => sayDone(client, `Saved ${of}`, saved, { kind: `storage ${of}`, count: 1, all: () => `Saved ${of}` });
  const finish = (of: string) => {
    onSaved?.(of);
    onClose();
  };
  const upload = useCollectionChange<{ name: string; photo: File }>({
    send: ({ name: of, photo: picture }, once) => {
      const body = new FormData();
      body.set("file", picture);
      return takeChange(take(api.POST("/api/v1/collections/{filename}/storage/{name}/image", { params: { path: { filename: file, name: of }, query: { response: "summary" } }, body: body as never, headers: once })));
    },
    onSaved: (saved, { name: of }) => {
      done(saved, of);
      finish(of);
    },
  });
  const change = useCollectionChange<Edited>({
    send: ({ storage: before, body, renamed, photo: picture }, once) => {
      const summary = { response: "summary" } as const;
      return takeChange(before
        ? take(api.PATCH("/api/v1/collections/{filename}/storage/{name}", { params: { path: { filename: file, name: before.name }, query: summary }, body: { ...body, renamed_dividers: renamed, ...(picture === null && { image_path: null }) }, headers: once }))
        : take(api.POST("/api/v1/collections/{filename}/storage", { params: { path: { filename: file }, query: summary }, body, headers: once })));
    },
    onSaved: (saved, { body, photo: picture }) => {
      done(saved, body.name);
      if (picture) upload.run({ name: body.name, photo: picture });
      else finish(body.name);
    },
  });
  const inside = layout === "binder" ? [pages, rows, cols] : [];
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [name, ...inside])) return;
    const kept = layout === "box" ? sections.map((one) => ({ ...one, name: one.name.trim() })).filter((one) => one.name) : [];
    const renamed = Object.fromEntries((storage?.dividers ?? []).concat(used).flatMap((before) => {
      const after = kept.find((one) => one.was === before)?.name ?? null;
      return layout === "box" && after !== before ? [[before, after]] : [];
    }));
    change.run({
      storage,
      renamed,
      photo,
      body: {
        name: name.value.trim(), type, description: description.trim(), layout_type: layout, dividers: [...new Set(kept.map((one) => one.name))],
        ...(layout === "binder" ? { pages: Number(pages.value), rows: Number(rows.value), cols: Number(cols.value) } : { pages: null, rows: null, cols: null }),
      },
    });
  };
  const choose = (next: string) => {
    setType(next);
    // What fits, until somebody decides otherwise.
    if (!storage && next === "Binder") setLayout("binder");
    if (!storage && next === "Box") setLayout("none");
  };
  const types = ["Box", "Binder", ...(["Box", "Binder"].includes(type) ? [] : [type])];
  const present = storage?.image_path && photo === undefined ? storagePhoto(file, storage.name, storage.image_path) : undefined;
  return (
    <form id={FORM} className="storage-form" onSubmit={submit}>
      <TextField label="Name" {...name.props} maxLength={100} autoComplete="off" />
      <section>
        <h3>Kind</h3>
        <Segmented label="Kind" value={type} onChange={choose} options={types.map((one) => ({ value: one, label: one }))} />
      </section>
      <TextField label="Description" value={description} onChange={(event) => setDescription(event.target.value)} autoComplete="off" />
      <section>
        <h3>Inside</h3>
        <Segmented label="Inside" value={layout} onChange={setLayout} options={[{ value: "none", label: "Just cards" }, { value: "binder", label: "Pages" }, { value: "box", label: "Sections" }]} />
      </section>
      {layout === "binder" && (
        <div className="storage-numbers">
          <TextField label="Pages" inputMode="numeric" {...pages.props} />
          <TextField label="Rows on a page" inputMode="numeric" {...rows.props} />
          <TextField label="Cards in a row" inputMode="numeric" {...cols.props} />
        </div>
      )}
      {layout === "box" && <Sections sections={sections} onChange={setSections} />}
      <section>
        <h3>Photo</h3>
        {(photo || present) && <Preview file={photo ?? undefined} address={present} onRemove={() => setPhoto(storage?.image_path ? null : undefined)} />}
        <FileDrop label={photo || present ? "Choose another photo" : "Choose a photo or drop it here"} hint="JPEG, PNG, WebP or GIF, at most 10 MB. Without one the most valuable cards are shown." accept=".jpg,.jpeg,.png,.webp,.gif" onFiles={([first]) => first && setPhoto(first)} />
      </section>
      <NotSavedNote change={change} />
      <NotSavedNote change={upload} />
    </form>
  );
}

function Sections({ sections, onChange }: { sections: Section[]; onChange: (sections: Section[]) => void }) {
  const [text, setText] = useState("");
  const add = () => {
    // Several at once with commas, as before.
    const fresh = text.split(",").map((one) => one.trim()).filter((one) => one && sections.every((other) => other.name !== one));
    if (fresh.length > 0) onChange([...sections, ...fresh.map((one) => ({ id: newId(), name: one }))]);
    setText("");
  };
  return (
    <section className="storage-sections">
      {sections.length > 0 && (
        <SortableList
          label="Sections"
          items={sections}
          onMove={onChange}
          render={(section) => (
            <>
              <span className="txt input"><input type="text" aria-label="Name of the section" value={section.name} onChange={(event) => onChange(sections.map((one) => (one.id === section.id ? { ...one, name: event.target.value } : one)))} /></span>
              <IconButton icon="close" label={`Remove the section ${section.name}`} onClick={() => onChange(sections.filter((one) => one.id !== section.id))} />
            </>
          )}
        />
      )}
      <div className="storage-add">
        <TextField
          label="New section"
          placeholder="Hand traps"
          value={text}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => {
            if (event.key !== "Enter") return;
            event.preventDefault(); // else the whole form is sent
            add();
          }}
          onBlur={add}
        />
        <Button onClick={add}><Icon name="plus" />Add</Button>
      </div>
    </section>
  );
}

function Preview({ file, address, onRemove }: { file: File | undefined; address: string | undefined; onRemove: () => void }) {
  const [own] = useState(() => new Map<File, string>());
  if (file && !own.has(file)) own.set(file, URL.createObjectURL(file));
  return (
    <div className="storage-preview">
      <img src={file ? own.get(file) : address} alt="This storage" />
      <Button small onClick={onRemove}>Remove photo</Button>
    </div>
  );
}
