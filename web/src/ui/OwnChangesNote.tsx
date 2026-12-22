import { useQuery } from "@tanstack/react-query";

import { migrationQuery } from "../data/ownChanges";
import { ButtonLink } from "./Button";
import { Note } from "./Note";

/** Without the own changes a new catalog would lose them, so nothing is updated until they can be read. */
export function OwnChangesNote() {
  const problem = useQuery(migrationQuery).data?.overlay_error;
  if (!problem) return null;
  return (
    <Note kind="bad" action={<ButtonLink small to="/settings?tab=backup">Backups</ButtonLink>}>
      The file with your own catalog changes is damaged. Cards are not updated until it is repaired.
      <br /><small>data/db/overlay.json: {problem}</small>
    </Note>
  );
}
