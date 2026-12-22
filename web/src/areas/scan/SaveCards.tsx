import { useState } from "react";

import { ApiError } from "../../api/errors";
import { cardsOf, type Item, type ScanSession } from "../../data/scan";
import { collectionName } from "../../data/openCollection";
import { Button, ButtonLink } from "../../ui/Button";
import { Select } from "../../ui/Field";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { seen, useItemsChange, type useSave, useSettings } from "./data";
import { ChangeDialog } from "./ItemDialog";
import { useLateWaiting } from "./sending";
import type { Target } from "./useTarget";

/** `save` belongs to the page: after a lost answer the cards may be gone from the list, and the way to find out has to stay. Saves the cards the page shows as ready, no others: one that comes in meanwhile waits for the next time. */
export function SaveCards({ save, session, ready, target }: { save: ReturnType<typeof useSave>; session: ScanSession; ready: readonly Item[]; target: Target }) {
  const { file, gone, asks, files = [], library } = target;
  const changeSettings = useSettings();
  const waiting = useLateWaiting();
  const [placing, setPlacing] = useState<readonly Item[]>();
  const change = useItemsChange();
  const { counts, settings: { same_for_all: { first_edition: first } } } = session;
  // Completed by an earlier answer for all; the one of now does not change them by itself.
  const other = ready.filter((item) => first !== null && item.for_all.includes("edition") && item.first_edition !== first);
  const open = counts.needs_review + counts.skipped;
  const problem = save.problem?.error;
  const missing = problem instanceof ApiError && problem.code === "storage_missing" ? (problem.current as { storages: string[] }).storages : undefined;
  if (!session.can_save && ready.length > 0) return <Note>This version cannot save scanned cards yet. They stay in the list.</Note>;
  return (
    <>
      {missing ? <div role="alert"><Note kind="bad" action={<Button small aria-haspopup="dialog" onClick={() => setPlacing(ready.filter(({ storage }) => storage && missing.includes(storage)))}>Choose a storage</Button>}>{save.problem?.text}</Note></div> : <NotSavedNote change={save} />}
      <ChangeDialog items={placing} library={library} onClose={() => setPlacing(undefined)} onDone={save.dismiss} />
      <NotSavedNote change={change} />
      {other.length > 0 && (
        <Note kind="warn" action={<Button small busy={change.busy} onClick={() => change.run({ action: "change", items: seen(other), first_edition: first })}>{other.length === 1 ? "Change it too" : "Change them too"}</Button>}>
          {cardsOf(other.length)} {other.length === 1 ? "stays" : "stay"} {first ? "Unlimited" : "1st Edition"}
        </Note>
      )}
      {ready.length > 0 && target.files?.length === 0 && <Note action={<ButtonLink small to="/">Home</ButtonLink>}>There is no collection yet. Create one to save these cards.</Note>}
      {ready.length > 0 && asks && (
        <Select label={gone ? `'${collectionName(gone)}' was deleted. Save these cards to` : "Save these cards to"} value="" onChange={({ target: { value } }) => changeSettings({ collection: value, defaults: { storage: null } })}>
          <option value="" disabled>Choose</option>
          {files.map((one) => <option key={one} value={one}>{collectionName(one)}</option>)}
        </Select>
      )}
      {ready.length > 0 && file && (
        <Button look="main" wide busy={save.busy} onClick={() => save.run({ collection: file, items: seen(ready) })}>Save {open > 0 ? `${ready.length.toLocaleString("en-US")} of ${cardsOf(ready.length + open)}` : cardsOf(ready.length)}</Button>
      )}
      {open > 0 && <ButtonLink look="quiet" wide to="/review">Review {cardsOf(open)}</ButtonLink>}
      {waiting > 0 && <Note>{waiting} {waiting === 1 ? "picture" : "pictures"} still to send. Save {waiting === 1 ? "its card" : "their cards"} after that.</Note>}
    </>
  );
}
