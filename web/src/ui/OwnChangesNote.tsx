import { useQuery, useQueryClient } from "@tanstack/react-query";

import { api, take } from "../api/client";
import { useChange } from "../data/change";
import { migrationQuery } from "../data/ownChanges";
import { timeWords } from "../data/text";
import { sayWithUndo } from "../data/undo";
import { Button, ButtonLink } from "./Button";
import { Note } from "./Note";
import { NotSavedNote } from "./NotSavedNote";

const SHOWS = ["app", "updates"] as const;

/** Updates go on with the good copy. Without one they would lose the own changes, so they wait. */
export function OwnChangesNote() {
  const client = useQueryClient();
  const status = useQuery(migrationQuery).data;
  const use = useChange({
    send: ({ keep }: { keep?: number }, once) => take(keep === undefined
      ? api.POST("/api/v1/db/overlay/last-good", { headers: once })
      : api.POST("/api/v1/db/overlay/last-good/keep-file", { body: { lost: keep }, headers: once })),
    refreshes: SHOWS,
    onSaved: (used, { keep }) => used && sayWithUndo(client, keep === undefined ? "Last good copy used" : "File kept as it is", SHOWS, (more) => take(api.POST("/api/v1/db/overlay/last-good/undo", { body: used, headers: more }))),
  });
  const problem = status?.overlay_error;
  if (!problem) return null;
  const copy = status.good_copy;
  const lost = copy?.lost ?? undefined;
  return (
    <>
      <Note kind="bad" action={copy ? <><Button small look="main" busy={use.busy} onClick={() => use.run({})}>Use the last good copy</Button>{lost !== undefined && <Button small disabled={use.busy} onClick={() => use.run({ keep: lost })}>Keep it as it is</Button>}</> : <ButtonLink small to="/settings?tab=backup">Backups</ButtonLink>}>
        {lost === undefined
          ? `The file with your own catalog changes is damaged. ${copy ? "OpenYuGi uses the last good copy, and you cannot change cards" : "Cards are not updated"} until it is repaired.`
          : `${lost === 1 ? "1 of your catalog changes is" : `${lost.toLocaleString("en-US")} of your catalog changes are`} missing. Another device may have taken ${lost === 1 ? "it" : "them"} back, or the file is damaged. OpenYuGi uses the last good copy, and you cannot change cards until you decide.`}
        {copy && <> The last good copy{copy.at ? ` was made ${timeWords(copy.at)}` : " has no date"}. {copy.missing === 0 ? lost === undefined && "Nothing changed in OpenYuGi is missing." : `${copy.missing === 1 ? "1 later change is" : `${copy.missing} later changes are`} not in it.`}</>}
        <br /><small>data/db/overlay.json{lost === undefined && `: ${problem}`}{copy && (lost === undefined ? ". This file is kept." : ". What you do not use is kept beside it.")}</small>
      </Note>
      <NotSavedNote change={use} />
    </>
  );
}
