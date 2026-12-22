import "./DeleteCollection.css";

import { useQuery, useQueryClient } from "@tanstack/react-query";

import { api, take } from "../api/client";
import { collectionQuery } from "../data/catalog";
import { useChange } from "../data/change";
import { OF_A_COLLECTION, setCollections } from "../data/collectionNames";
import { collectionName } from "../data/openCollection";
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
    send: ({ filename, revision }: { filename: string; revision: string | undefined }, once) =>
      take(api.DELETE("/api/v1/collections/{filename}", { params: { path: { filename } }, headers: { ...once, ...(revision && { "If-Match": `"${revision}"` }) } })),
    refreshes: OF_A_COLLECTION,
    onSaved: (gone, { filename }) => {
      setCollections(client, (files) => files.filter((other) => other !== filename));
      if (!gone) say(`Deleted ${collectionName(filename)}`);
      else {
        sayWithUndo(client, `Deleted ${collectionName(filename)}, ${counted(gone.copies, "copy")}`, OF_A_COLLECTION, (once) =>
          take(api.POST("/api/v1/collections/deleted/{deleted_id}/restore", { params: { path: { deleted_id: gone.deleted_id } }, headers: once })));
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
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="confirm" busy={change.busy} onClick={() => change.run({ filename: file, revision: data?.revision })}>{copies ? `Delete ${counted(copies, "copy")}` : "Delete"}</Button></>}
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
