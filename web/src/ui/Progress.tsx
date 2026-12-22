import "./Progress.css";

import type { ReactNode } from "react";

interface ProgressProps {
  label: string;
  done: number;
  /** Undefined while it is not known. */
  total: number | undefined;
  /** Behind the label; `12 of 40` if left out. */
  text?: ReactNode;
}

/** How far something is: a job that runs, or how complete a set is. */
export function Progress({ label, done, total, text }: ProgressProps) {
  const known = total !== undefined && total > 0;
  return (
    <div className="progress">
      <div><span>{label}</span><span>{text ?? (known ? `${done} of ${total}` : done)}</span></div>
      <progress aria-label={label} max={known ? total : undefined} value={known ? Math.min(done, total) : undefined} />
    </div>
  );
}
