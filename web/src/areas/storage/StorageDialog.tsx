import { useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import { api, take } from "../../api/client";
import { storagePhoto } from "../../data/addresses";
import { ApiError } from "../../api/errors";
import { type CollectionChange, takeChange, useCollectionChange } from "../../data/collectionChange";
import { useFormCollection } from "../../data/openCollection";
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
import { changesOf, type Edited, type Form, isSame, type Layout, mergedSections, NEW, newId, saveOnTop, type Section } from "./editStorage";
import { BINDER, binderOf } from "./layout";

const FORM = "storage-form";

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
function StorageForm({ storage: now, start = "", file: opened, names, sections: used = [], onClose, onSaved }: Omit<StorageDialogProps, "open">) {
  const client = useQueryClient();
  const file = useFormCollection(opened).file!;
  const [storage, setStorage] = useState(now); // what the form started with
  const [revisions] = useState(() => new Map<string, string>());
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
  const [typed, setTyped] = useState(""); // in the field for new sections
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
    send: ({ storage: before, body, renamed, photo: picture }, once) =>
      before
        ? saveOnTop(file, before, changesOf(before, body, renamed, picture), once, revisions)
        : takeChange(take(api.POST("/api/v1/collections/{filename}/storage", { params: { path: { filename: file }, query: { response: "summary" } }, body, headers: once }))),
    onSaved: (saved, { body, photo: picture }) => {
      done(saved, body.name);
      if (!picture) return finish(body.name);
      // If the photo fails, the rest is there already, and the form goes on from it.
      setStorage({ ...(storage ?? NEW), ...body });
      setSections((all) => all.filter((one) => one.name.trim()).map((one) => ({ ...one, was: one.name.trim() })));
      setTimeout(() => upload.run({ name: body.name, photo: picture }));
    },
    onNotSaved: ({ error }) => {
      const present = error instanceof ApiError && error.code === "revision_changed" ? (error.current as Storage | undefined) : undefined;
      if (present && "card_count" in present && storage) takeOver(storage, present);
    },
  });
  /** Fields that nobody touched here show what another device made of them. */
  const takeOver = (before: Storage, present: Storage) => {
    if (type === before.type) setType(present.type);
    if (description.trim() === (before.description ?? "")) setDescription(present.description ?? "");
    if (layout === (before.layout_type ?? "none")) setLayout(present.layout_type ?? "none");
    for (const [field, what] of [[pages, "pages"], [rows, "rows"], [cols, "cols"]] as const) {
      if (field.value === `${before[what] ?? BINDER[what]}`) field.set(`${present[what] ?? BINDER[what]}`);
    }
    setSections((mine) => mergedSections(mine, before.dividers ?? [], present.dividers ?? []));
    setStorage(present);
  };
  const inside = layout === "binder" ? [pages, rows, cols] : [];
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [name, ...inside])) return;
    // What is still in the field counts too: a quick press on Save can come before the field has handed it over.
    const kept = layout === "box" ? withNew(sections, typed).map((one) => ({ ...one, name: one.name.trim() })).filter((one) => one.name) : [];
    const renamed = Object.fromEntries((storage?.dividers ?? []).concat(used).flatMap((before) => {
      const after = kept.find((one) => one.was === before)?.name ?? null;
      return layout === "box" && after !== before ? [[before, after]] : [];
    }));
    // Sections that only the cards name are listed at the storage once somebody changes them here.
    const listed = [...new Set(kept.map((one) => one.name))];
    const started = [...new Set([...(storage?.dividers ?? []), ...used])];
    const body: Form = {
      name: name.value.trim(), type, description: description.trim(), layout_type: layout, dividers: storage && isSame(listed, started) ? (storage.dividers ?? []) : listed,
      ...(layout === "binder" ? { pages: Number(pages.value), rows: Number(rows.value), cols: Number(cols.value) } : { pages: null, rows: null, cols: null }),
    };
    if (change.problem?.saved === "unknown") change.again(); // first it has to be known
    else if (!storage || Object.keys(changesOf(storage, body, renamed, photo)).length > 0) change.run({ storage, renamed, photo, body });
    else if (!photo) onClose();
    else if (upload.problem?.saved === "unknown") upload.again();
    else upload.run({ name: storage.name, photo });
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
      {layout === "box" && <Sections sections={sections} onChange={setSections} text={typed} onText={setTyped} />}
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

/** Several at once with commas, as before. */
function withNew(sections: Section[], text: string): Section[] {
  const fresh = text.split(",").map((one) => one.trim()).filter((one) => one && sections.every((other) => other.name !== one));
  return fresh.length > 0 ? [...sections, ...fresh.map((one) => ({ id: newId(), name: one }))] : sections;
}

function Sections({ sections, onChange, text, onText }: { sections: Section[]; onChange: (sections: Section[]) => void; text: string; onText: (text: string) => void }) {
  const add = () => {
    onChange(withNew(sections, text));
    onText("");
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
          onChange={(event) => onText(event.target.value)}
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
