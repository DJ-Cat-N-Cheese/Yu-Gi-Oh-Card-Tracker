import { useQuery } from "@tanstack/react-query";

import { cardsOf, type Item, itemsQuery, type ScanSession } from "../../data/scan";
import { collectionName } from "../../data/openCollection";
import { Button, ButtonLink } from "../../ui/Button";
import { Select } from "../../ui/Field";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { seen, useItemsChange, type useSave, useSettings } from "./data";
import { useLateWaiting } from "./sending";
import type { Target } from "./useTarget";

const NOWHERE = "\n"; // no storage can be called that

/** `save` belongs to the page: after a lost answer the cards may be gone from the list, and the way to find out has to stay. Saves the cards the page shows as ready, no others: one that comes in meanwhile waits for the next time. */
export function SaveCards({ save, session, ready, target }: { save: ReturnType<typeof useSave>; session: ScanSession; ready: readonly Item[]; target: Target }) {
  const { file, gone, asks, files = [], library } = target;
  const changeSettings = useSettings();
  const waiting = useLateWaiting();
  const change = useItemsChange();
  const { counts, settings: { defaults, same_for_all: { first_edition: first } } } = session;
  // Completed by an earlier answer for all; the one of now does not change them by itself.
  const other = ready.filter((item) => first !== null && item.for_all.includes("edition") && item.first_edition !== first);
  const open = counts.needs_review + counts.skipped;
  // Deleted, or the cards go to another collection now. A card waits until somebody says where it goes instead.
  const waitingCards = (useQuery(itemsQuery).data ?? []).filter(({ state }) => state === "ready" || state === "needs_review");
  const storages = library?.collection?.file === file ? library?.storages : undefined;
  const missing = storages && [defaults.storage, ...waitingCards.map(({ storage }) => storage)].find((one) => one && !storages.some(({ name }) => name === one));
  const putInto = (storage: string | null) => {
    const some = waitingCards.filter((item) => item.storage === missing);
    if (defaults.storage === missing) changeSettings({ defaults: { storage } });
    if (some.length > 0) change.run({ action: "change", items: seen(some), storage });
    save.dismiss();
  };
  if (!session.can_save && ready.length > 0) return <Note>This version cannot save scanned cards yet. They stay in the list.</Note>;
  return (
    <>
      <NotSavedNote change={save} />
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
      {missing && (
        <Select label={`${target.name} has no storage '${missing}'. Put its cards in`} value="" disabled={change.busy} onChange={({ target: { value } }) => putInto(value === NOWHERE ? null : value)}>
          <option value="" disabled>Choose</option>
          <option value={NOWHERE}>No storage</option>
          {storages.map(({ name }) => <option key={name} value={name}>{name}</option>)}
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
