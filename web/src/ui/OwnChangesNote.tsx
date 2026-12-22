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

/** Without the own changes a new catalog would lose them, so nothing is updated until they can be read. */
export function OwnChangesNote() {
  const client = useQueryClient();
  const status = useQuery(migrationQuery).data;
  const use = useChange({
    send: (_: { use: "copy" }, once) => take(api.POST("/api/v1/db/overlay/last-good", { headers: once })),
    refreshes: SHOWS,
    onSaved: (used) => used && sayWithUndo(client, "Last good copy used. Cards are updated again", SHOWS, (more) => take(api.POST("/api/v1/db/overlay/last-good/undo", { body: used, headers: more }))),
  });
  const problem = status?.overlay_error;
  if (!problem) return null;
  const copy = status.good_copy;
  return (
    <>
      <Note kind="bad" action={copy ? <Button small look="main" busy={use.busy} onClick={() => use.run({ use: "copy" })}>Use the last good copy</Button> : <ButtonLink small to="/settings?tab=backup">Backups</ButtonLink>}>
        The file with your own catalog changes is damaged. Cards are not updated until it is repaired.
        {copy && <> The last good copy{copy.at ? ` was made ${timeWords(copy.at)}` : " has no date"}. {copy.missing === 0 ? "Nothing changed in OpenYuGi is missing." : `${copy.missing === 1 ? "1 later change is" : `${copy.missing} later changes are`} not in it.`}</>}
        <br /><small>data/db/overlay.json: {problem}{copy && ". This file is kept."}</small>
      </Note>
      <NotSavedNote change={use} />
    </>
  );
}
