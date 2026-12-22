import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import { useFormStart } from "../../data/formStart";
import { ChangedMeanwhile } from "../../ui/ChangedMeanwhile";
import { RadioList, TextField } from "../../ui/Field";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { sayDone } from "../../data/undo";
import { say } from "../../ui/say";
import { deckName, decksCounted, folderName, type Listed, noteLists, otherFolders, type Place, sayDeleted } from "./data";
import { FolderSelect, FormDialog } from "./DeckDialogs";
import { folderColor, type FolderNode, folderPath, isInside, NO_FOLDER } from "./deckList";

const COLORS = [
  { value: "", name: "No colour" }, { value: "#5e86dc", name: "Blue" }, { value: "#cc7a3e", name: "Orange" }, { value: "#1a9478", name: "Green" },
  { value: "#db6ba3", name: "Pink" }, { value: "#c9a8f5", name: "Violet" }, { value: "#e9c06f", name: "Yellow" }, { value: "#f2958c", name: "Red" },
];
/** The server takes only these in a new name. */
const NAME = /^[\p{L}\p{N} _-]+$/u;

type Look = { color?: string; description?: string };

/** A new folder, or one that is changed. `parent`: where a new one lies. */
export function FolderDialog({ folder, parent = NO_FOLDER, onClose, onSaved }: { folder?: FolderNode | undefined; parent?: string; onClose: () => void; onSaved: (path: string) => void }) {
  const client = useQueryClient();
  const [name, setName] = useState(folder?.name ?? "");
  const [above, setAbove] = useState(folder ? (folder.path.includes("/") ? folder.path.slice(0, folder.path.lastIndexOf("/")) : NO_FOLDER) : parent);
  const [color, setColor] = useState(folderColor(folder?.color) ?? "");
  const [description, setDescription] = useState(folder?.description ?? "");
  const [error, setError] = useState<string>();
  const save = useChange({
    send: async (to: { path: string } & Look & { expected?: Look }, once) => {
      if (!folder) return take(api.POST("/api/v1/deck-folders", { body: { path: to.path, color: to.color ?? "", description: to.description ?? "", icon: "folder" }, headers: once }));
      if (to.path === folder.path) return take(api.PATCH("/api/v1/deck-folders", { body: to, headers: once }));
      return take(api.POST("/api/v1/deck-folders/rename", { body: { ...to, path: folder.path, new_path: to.path }, headers: once }));
    },
    refreshes: ["decks"],
    onSaved: (saved, to) => {
      const path = saved?.path ?? to.path;
      const called = path.split("/").at(-1)!;
      onClose();
      if (saved?.undo_id) sayDone(client, !folder ? `${called} created` : folder.path === path ? `${called} changed` : `${folder.name} is now ${path}`, saved);
      if (folder) otherFolders.remember(folder.path, path);
      onSaved(path);
    },
  });
  const look = { color: folderColor(folder?.color) ?? "", description: folder?.description ?? "" };
  const form = useFormStart(look, { color, description }, (put) => {
    if (put.color !== undefined) setColor(put.color);
    if (put.description !== undefined) setDescription(put.description);
  });
  const submit = () => {
    if (save.problem?.saved === "unknown") return save.again(); // first it has to be known
    if (!form.isClear()) return;
    const next = name.trim();
    if (!next) setError("Give the folder a name.");
    else if (next !== folder?.name && !NAME.test(next)) setError("Only letters, digits, spaces, - and _ are possible.");
    else {
      const path = folderPath(next, above);
      const now = { color, description: description.trim() };
      const only = (all: Look): Look => Object.fromEntries(form.changed.map((key) => [key, all[key] ?? ""]));
      if (!folder) save.run({ path, ...now });
      else if (path === folder.path && form.changed.length === 0) onClose();
      else save.run({ path, ...only(now), ...(form.changed.length > 0 && { expected: only(folder) }) });
    }
  };
  return (
    <FormDialog open title={folder ? "Change folder" : "New folder"} onClose={onClose} onSubmit={submit} submit={folder ? "Save" : "Create"} busy={save.busy}>
      <TextField
        label="Name"
        value={name}
        maxLength={60}
        autoComplete="off"
        error={error}
        onChange={(event) => {
          setName(event.target.value);
          setError(undefined);
        }}
      />
      <FolderSelect label="Inside" value={above} onChange={setAbove} without={(path) => folder !== undefined && isInside(path, folder.path)} />
      <fieldset className="decks-colors">
        <legend>Colour</legend>
        {COLORS.map((one) => (
          <button key={one.value} type="button" aria-label={one.name} data-tip={one.name} aria-pressed={color === one.value} onClick={() => setColor(one.value)}>
            <span style={{ background: one.value || undefined }} />
          </button>
        ))}
      </fieldset>
      <TextField label="Description" value={description} maxLength={300} onChange={(event) => setDescription(event.target.value)} />
      <ChangedMeanwhile form={form} fields={{ color: ["Colour", (value) => COLORS.find((one) => one.value === value)?.name ?? value], description: ["Description"] }} />
      <NotSavedNote change={save} />
    </FormDialog>
  );
}

type Mode = "move_to_main" | "delete_contents";

/** Deletes a folder. */
export function useDeleteFolder(onDeleted: () => void) {
  const client = useQueryClient();
  const listed = useRef<Listed>(new Map());
  const remove = useChange({
    send: ({ folder, mode }: { folder: FolderNode; mode: Mode }, once) => {
      noteLists(client, listed.current);
      return take(api.DELETE("/api/v1/deck-folders", { params: { query: { path: folder.path, mode } }, headers: once }));
    },
    refreshes: ["decks"],
    onSaved: (result, { folder }) => {
      const stays = result?.folder_stays;
      const count = folder.total_count;
      if (stays) {
        const [first] = result.errors;
        say(first ? `${folder.name} stays. ${deckName(first["filename"]!)} could not be ${result.undo.length > 0 ? "deleted" : "moved or deleted"}: ${first["error"]}`
          : `${folder.name} stays: ${result.left.slice(0, 3).join(", ")} ${result.left.length === 1 ? "is" : "are"} still in it`, { bad: true });
      } else onDeleted();
      const deleted = result?.undo.length ?? 0;
      const isGone = (deck: Place) => `${deck.folder}/`.startsWith(`${folder.path}/`) && !result!.errors.some((left) => left["folder"] === deck.folder && left["filename"] === deck.filename);
      if (deleted > 0) sayDeleted(client, stays ? `${decksCounted(deleted)} deleted` : `${folder.name} and ${decksCounted(deleted)} deleted`, isGone, result!.undo_id, listed.current);
      else if (!stays && count > 0) sayDone(client, `${folder.name} deleted. ${decksCounted(count)} moved to ${folderName(NO_FOLDER)}`, result);
      else if (!stays) sayDone(client, `${folder.name} deleted`, result);
    },
  });
  return { remove };
}

/** Asks because there is a choice: what happens to the decks in it. */
export function DeleteFolderDialog({ folder, onClose, onDeleted }: { folder: FolderNode; onClose: () => void; onDeleted: () => void }) {
  const [mode, setMode] = useState<Mode>("move_to_main");
  const count = folder.total_count;
  const { remove } = useDeleteFolder(() => {
    onClose();
    onDeleted();
  });
  return (
    <FormDialog open title={`Delete the folder “${folder.name}”?`} onClose={onClose} onSubmit={() => remove.run({ folder, mode })} submit="Delete folder" busy={remove.busy} danger>
      <p>It holds {decksCounted(count)}, folders inside it included.</p>
      <RadioList
        label="What happens to the decks"
        value={mode}
        onChange={setMode}
        options={[
          { value: "move_to_main", label: <>Keep the decks{" "}<small>They move to “{folderName(NO_FOLDER)}”</small></> },
          { value: "delete_contents", label: <>Delete the folder and {count === 1 ? "its deck" : `all ${count} decks`}{" "}<small>You can undo it. Your cards are not touched</small></> },
        ]}
      />
      <NotSavedNote change={remove} />
    </FormDialog>
  );
}
