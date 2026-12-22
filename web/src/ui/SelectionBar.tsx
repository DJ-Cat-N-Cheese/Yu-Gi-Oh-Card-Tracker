import "./SelectionBar.css";

import type { ReactNode } from "react";

import { Button } from "./Button";

/** What can be done with the ticked rows. Stays in view at the bottom; not there while nothing is ticked. */
export function SelectionBar({ count, unit = "card", onClear, children }: { count: number; unit?: string; onClear: () => void; children: ReactNode }) {
  return (
    <>
      <span className="sr" role="status">{count > 0 && `${count} selected`}</span>
      {count > 0 && (
        <div className="selbar" role="group" aria-label="Selection">
          <b>{count === 1 ? `1 ${unit}` : `${count} ${unit}s`}</b>
          {children}
          <Button look="quiet" onClick={onClear}>Clear</Button>
        </div>
      )}
    </>
  );
}
