import { useEffect, useRef } from "react";

import type { Change } from "../data/change";
import { Button } from "./Button";
import { lostFocus } from "./lostFocus";
import { Note } from "./Note";
import { useInSight } from "./useInSight";

/** Says that a change failed, whether it may have been saved all the same, and offers to try again. Stands at the form. */
export function NotSavedNote({ change }: { change: Change }) {
  const note = useRef<HTMLDivElement>(null);
  // On a page the note stands beside what was pressed. In a window the end of the form may be out of sight.
  useInSight(note, change.problem, { only: ".dialog" });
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
            change.problem.conflict ? <Button small onClick={change.dismiss}>OK</Button> : <>
              <Button small busy={change.busy} onClick={change.again}>{change.problem.look ? "Do it again" : "Try again"}</Button>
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
