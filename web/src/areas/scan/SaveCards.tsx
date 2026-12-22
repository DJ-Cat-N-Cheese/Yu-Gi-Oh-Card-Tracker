import { cardsOf, type Item, type ScanSession } from "../../data/scan";
import { Button, ButtonLink } from "../../ui/Button";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { seen, type useSave } from "./data";
import type { Target } from "./useTarget";

/** `save` belongs to the page: after a lost answer the cards may be gone from the list, and the way to find out has to stay. Saves the cards the page shows as ready, no others: one that comes in meanwhile waits for the next time. */
export function SaveCards({ save, session, ready, target, filtered = false }: { save: ReturnType<typeof useSave>; session: ScanSession; ready: readonly Item[]; target: Target; filtered?: boolean }) {
  const { file } = target;
  if (!session.can_save && ready.length > 0) return <Note>This version cannot save scanned cards yet. They stay in the list.</Note>;
  return (
    <>
      <NotSavedNote change={save} />
      {ready.length > 0 && file === null && <Note action={<ButtonLink small to="/">Home</ButtonLink>}>There is no collection yet. Create one to save these cards.</Note>}
      {ready.length > 0 && file && (
        <Button look="main" wide busy={save.busy} onClick={() => save.run({ collection: file, items: seen(ready) })}>Save {filtered && ready.length > 1 && "all "}{cardsOf(ready.length)}</Button>
      )}
    </>
  );
}
