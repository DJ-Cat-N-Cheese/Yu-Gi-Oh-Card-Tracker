import type { Change } from "../data/change";
import { Button } from "./Button";
import { Note } from "./Note";

/** Says that a change failed, whether it may have been saved all the same, and offers to try again. Stands at the form. */
export function NotSavedNote({ change }: { change: Change }) {
  return (
    <div role="alert">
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
