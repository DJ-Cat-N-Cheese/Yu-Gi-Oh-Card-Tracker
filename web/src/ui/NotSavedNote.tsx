import { useEffect, useRef } from "react";

import { ApiError } from "../api/errors";
import type { Change } from "../data/change";
import { Button, ButtonLink } from "./Button";
import { lostFocus } from "./lostFocus";
import { Note } from "./Note";
import { useInSight } from "./useInSight";

/** Says that a change failed, whether it may have been saved all the same, and offers to try again. Stands at the form. */
export function NotSavedNote({ change, allowDismiss = false }: { change: Change; allowDismiss?: boolean }) {
  const note = useRef<HTMLDivElement>(null);
  // On a page the note stands beside what was pressed. In a window the end of the form may be out of sight.
  useInSight(note, change.problem, { only: ".dialog" });
  const error = change.problem?.error;
  const isLocked = change.problem?.saved === "unknown";
  useEffect(() => {
    if (!isLocked) return;
    const control = lostFocus.take();
    if (!control) return;
    note.current?.querySelector("button")?.focus();
    // The answer is known: back, unless somebody went on elsewhere.
    return () => void setTimeout(() => document.activeElement === document.body && control.focus());
  }, [isLocked]);
  return (
    <div role="alert" ref={note}>
      {change.problem && (
        <Note
          kind="bad"
          action={
            change.problem.conflict ? <Button small onClick={change.dismiss}>OK</Button>
            : change.problem.final ? allowDismiss && <Button small look="quiet" onClick={change.dismiss}>Dismiss</Button>
            : error instanceof ApiError && error.code === "own_changes_damaged" ? <ButtonLink small to="/updates">Updates</ButtonLink> : <>
              <Button small busy={change.busy} onClick={change.again}>{change.problem.look ? "Do it again" : "Try again"}</Button>
              {allowDismiss && !isLocked && <Button small look="quiet" disabled={change.busy} onClick={change.dismiss}>Dismiss</Button>}
              {change.problem.look && <Button small disabled={change.busy} onClick={change.settle}>It is saved</Button>}
            </>
          }
        >
          {change.problem.text}
        </Note>
      )}
    </div>
  );
}
