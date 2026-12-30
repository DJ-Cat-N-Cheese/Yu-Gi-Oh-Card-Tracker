import { useIsMutating } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { Button, ButtonLink } from "../../ui/Button";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { type Draft, type Shown, useDraftChanging, type useSaveImport } from "./data";
import { MoneyQuestions } from "./Options";
import { RatesUsed } from "./RatesUsed";
import { Removals } from "./Removals";
import { askedElsewhere, saveLabel, some } from "./words";

type Save = ReturnType<typeof useSaveImport>;
const REMOVES = ["replace", "subtract"];

/** Saves exactly what is shown. As long as a correction of this import is on its way, the button waits for it and keeps no press. */
export function SaveButton({ draft, save, wide = false }: { draft: Draft; save: Save; wide?: boolean }) {
  const waiting = useIsMutating() > 0;
  const changing = useDraftChanging(draft.id);
  // A press while something else is being saved is kept and carried out then, with what was shown at the press.
  const [pressed, setPressed] = useState<{ shown: Shown; due: boolean }>();
  if (pressed && changing) setPressed(undefined); // what was pressed is not what comes out of the change
  else if (pressed && !pressed.due && !waiting) setPressed({ ...pressed, due: true });
  const { revision, base } = draft;
  const { run } = save;
  useEffect(() => {
    if (pressed?.due) run(pressed.shown);
  }, [pressed, run]);
  if (draft.block_reason || draft.state !== "ready") return null;
  return (
    <Button data-saves look={REMOVES.includes(draft.options.mode) ? "confirm" : "main"} wide={wide} busy={save.busy || changing || pressed?.due === false} onClick={() => {
      if (save.isRunning()) return; // the second of a double press: what it asks for is being done
      if (waiting) setPressed({ shown: { revision, base }, due: false });
      else run({ revision, base });
    }}>
      {saveLabel(draft)}
    </Button>
  );
}

/** What stands in the way of saving, or stays behind, and what to do about it. */
export function SaveNotes({ draft, save }: { draft: Draft; save: Save }) {
  const [looking, setLooking] = useState(false);
  const { saves, block_reason: reason, options } = draft;
  const replaced = options.record_purchase ? draft.present.replaces : saves.new_prices;
  const decide = <ButtonLink small to={`/import/${draft.id}/rows?part=${(draft.counts.needs_decision ?? 0) > 0 ? "decide" : "unread"}`}>Decide</ButtonLink>;
  return (
    <>
      <NotSavedNote change={save} />
      <MoneyQuestions draft={draft} />
      <RatesUsed draft={draft} />
      {draft.state === "ready" && reason && !askedElsewhere(draft) && <Note kind="warn" action={saves.open_rows > 0 && options.collection ? decide : undefined}>{reason}</Note>}
      {draft.state === "ready" && saves.removed > 0 && (
        <Note kind="warn" action={<Button small onClick={() => setLooking(true)}>View what goes</Button>}>
          {some(saves.removed, "copy", "copies")} will be removed from {some(saves.removed_stacks, "place")}. You can undo it.
        </Note>
      )}
      {draft.state === "ready" && saves.kept_storages > 0 && <Note>{saves.kept_storages === 1 ? "1 storage is not in the file. It stays, empty." : `${some(saves.kept_storages, "storage")} are not in the file. They stay, empty.`}</Note>}
      {draft.state === "ready" && options.overwrite_prices && replaced > 0 && <Note kind="warn">{some(replaced, "copy gets", "copies get")} the new price.</Note>}
      <Removals id={draft.id} open={looking} onClose={() => setLooking(false)} />
    </>
  );
}
