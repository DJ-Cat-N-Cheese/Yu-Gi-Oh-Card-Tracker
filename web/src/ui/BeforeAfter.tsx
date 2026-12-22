import "./BeforeAfter.css";

import type { ReactNode } from "react";

interface BeforeAfterProps {
  /** What it is a value of, in front of both. */
  label?: string;
  /** Left out: there was nothing. */
  before?: ReactNode;
  /** Left out: nothing is left. */
  after?: ReactNode;
}

/** `old → new`, read as "from old to new". It wraps before the arrow; nothing is cut off. */
export function BeforeAfter({ label, before = "not there", after = "removed" }: BeforeAfterProps) {
  return (
    <span className="before-after">
      {label && <span className="before-after-old">{label}</span>}
      <span className="before-after-old"><span className="sr"> from </span>{before}</span>{" "}
      <span className="before-after-new"><span aria-hidden="true">→ </span><span className="sr">to </span><b>{after}</b></span>
      <span className="sr">. </span>
    </span>
  );
}
