import { type ReactNode, useRef } from "react";

import { Note } from "../../ui/Note";
import { useInSight } from "../../ui/useInSight";

/** Two ways to go on, and Save alone is refused again. So it is brought into sight each time. */
export function Decision({ reason, action, children }: { reason: unknown; action: ReactNode; children: ReactNode }) {
  const note = useRef<HTMLDivElement>(null);
  useInSight(note, reason, { focus: true });
  return <div role="alert" ref={note} tabIndex={-1}><Note kind="warn" action={action}>{children}</Note></div>;
}
