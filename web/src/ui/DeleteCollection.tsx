import "./DeleteCollection.css";

import { useQuery, useQueryClient } from "@tanstack/react-query";

import { api, take } from "../api/client";
import { collectionQuery } from "../data/catalog";
import { type Once, useChange } from "../data/change";
import { collectionDeleted, deletingHere, deletionFailed, goneText, OF_A_COLLECTION, setCollections } from "../data/collectionNames";
import { collectionName, lastShown } from "../data/openCollection";
import { preferencesQuery, rememberChoice } from "../data/preferences";
import { sayWithUndo } from "../data/undo";
import { Button } from "./Button";
import { Dialog } from "./Dialog";
import { counted } from "./Figures";
import { Note } from "./Note";
import { NotSavedNote } from "./NotSavedNote";
import { say } from "./say";

interface Props {
  file: string;
  /** Its name when the window opened. */
  was: string;
  onClose: () => void;
}

export const NowCalled = ({ file, was }: Pick<Props, "file" | "was">) => (file === was ? null : <Note>{collectionName(was)} is now called {collectionName(file)}.</Note>);

/** Asks with the number of copies, and says how to get them back. */
export function DeleteCollection({ file, was, onClose }: Props) {
  const client = useQueryClient();
  const { data, error } = useQuery(collectionQuery(file));
  const name = collectionName(file);
  const change = useChange({
    // Only the copies that were counted here: if there are others by now, the server refuses, and the window counts again.
    send: ({ filename, revision, wasOpen }: { filename: string; revision: string | undefined; wasOpen: boolean }, once) => {
      if (wasOpen) deletingHere(filename); // with every try
      return take(api.DELETE("/api/v1/collections/{filename}", { params: { path: { filename } }, headers: { ...once, ...(revision && { "If-Match": `"${revision}"` }) } }));
    },
    refreshes: OF_A_COLLECTION,
    onNotSaved: (_, { filename, wasOpen }) => deletionFailed(client, filename, wasOpen),
    onSaved: (gone, { filename, wasOpen }) => {
      const next = collectionDeleted(client, filename, wasOpen);
      const said = next === undefined ? `Deleted ${collectionName(filename)}${gone ? `, ${counted(gone.copies, "copy")}` : ""}` : goneText(filename, next);
      if (!gone) say(said);
      else {
        let isOpen = false;
        const restore = async (once: Once) => {
          const chosen = () => client.getQueryData(preferencesQuery.queryKey);
          const stayed = chosen()?.replaced_collection === filename; // the server forgets it when the collection is back
          await take(api.POST("/api/v1/collections/deleted/{deleted_id}/restore", { params: { path: { deleted_id: gone.deleted_id } }, headers: once }));
          setCollections(client, (files) => (files.includes(filename) ? files : [...files, filename]));
          // Open again, unless somebody has chosen another one since.
          isOpen = next !== undefined && stayed && (chosen()?.replaced_collection === filename || chosen()?.collection === filename);
          if (isOpen) rememberChoice(client, { collection: filename });
        };
        sayWithUndo(client, said, OF_A_COLLECTION, restore, undefined, () => `'${collectionName(filename)}' is back.${isOpen ? ` You are now in '${collectionName(filename)}'.` : ""}`);
      }
      onClose();
    },
  });
  const copies = data?.entries.quantity.reduce((all, one) => all + one, 0);
  const what = [copies !== undefined && counted(copies, "copy"), data && data.storages.length > 0 && `${data.storages.length} ${data.storages.length === 1 ? "storage" : "storages"}`].filter(Boolean).join(" and ");
  return (
    <Dialog
      open
      onClose={onClose}
      title={`Delete ${name}?`}
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="confirm" busy={change.busy} onClick={() => change.run({ filename: file, revision: data?.revision, wasOpen: lastShown() === file })}>{copies ? `Delete ${counted(copies, "copy")}` : "Delete"}</Button></>}
    >
      <div className="delete-collection">
        <p>{data ? <>This takes <b>{what}</b> out of what you own.</> : error ? "How many copies it holds could not be loaded." : "Counting the copies …"}</p>
        <p>Your scans and purchases stay. Undo brings everything back, and later “Deleted collections” in the menu of the collections.</p>
        {!change.busy && !change.problem && <NowCalled file={file} was={was} />}
        {change.problem?.conflict ? <div role="alert"><Note kind="warn">It was changed just now on another device. Look at the number again.</Note></div> : <NotSavedNote change={change} />}
      </div>
    </Dialog>
  );
}
