import { cardsOf, type Item, type ScanSession } from "../../data/scan";
import { Button, ButtonLink } from "../../ui/Button";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { seen, useItemsChange, type useSave } from "./data";
import type { Target } from "./useTarget";

/** `save` belongs to the page: after a lost answer the cards may be gone from the list, and the way to find out has to stay. Saves the cards the page shows as ready, no others: one that comes in meanwhile waits for the next time. */
export function SaveCards({ save, session, ready, target }: { save: ReturnType<typeof useSave>; session: ScanSession; ready: readonly Item[]; target: Target }) {
  const { file } = target;
  const change = useItemsChange();
  const { counts, settings: { same_for_all: { first_edition: first } } } = session;
  // Completed by an earlier answer for all; the one of now does not change them by itself.
  const other = ready.filter((item) => first !== null && item.for_all.includes("edition") && item.first_edition !== first);
  const open = counts.needs_review + counts.skipped;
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
      {ready.length > 0 && file === null && <Note action={<ButtonLink small to="/">Home</ButtonLink>}>There is no collection yet. Create one to save these cards.</Note>}
      {ready.length > 0 && file && (
        <Button look="main" wide busy={save.busy} data-tip={open > 0 ? `${cardsOf(open)} ${open === 1 ? "waits" : "wait"} in Review` : undefined} onClick={() => save.run({ collection: file, items: seen(ready) })}>Save {open > 0 ? `${ready.length.toLocaleString("en-US")} of ${cardsOf(ready.length + open)}` : cardsOf(ready.length)}</Button>
      )}
    </>
  );
}
