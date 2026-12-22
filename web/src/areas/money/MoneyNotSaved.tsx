import { useRef } from "react";

import type { Change } from "../../data/change";
import { Button } from "../../ui/Button";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { useInSight } from "../../ui/useInSight";
import { GONE, isGone } from "./data";

/** `NotSavedNote` for a change of one entry. If somebody deleted the entry, the only way on is out of here. */
export function MoneyNotSaved({ change, onClose }: { change: Change; onClose: () => void }) {
  return change.problem?.saved === "no" && isGone(change.problem.error) ? <Gone problem={change.problem} onClose={onClose} /> : <NotSavedNote change={change} />;
}

function Gone({ problem, onClose }: { problem: unknown; onClose: () => void }) {
  const note = useRef<HTMLDivElement>(null);
  useInSight(note, problem);
  return <div role="alert" ref={note}><Note kind="bad" action={<Button small onClick={onClose}>Close</Button>}>{GONE} Nothing was changed.</Note></div>;
}
