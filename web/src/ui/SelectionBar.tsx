import "./SelectionBar.css";

import type { ReactNode } from "react";

import { Button } from "./Button";
import { counted } from "./Figures";

/** What can be done with the ticked rows. Stays in view at the bottom; not there while nothing is ticked. */
export function SelectionBar({ count, unit = "card", onClear, children }: { count: number; unit?: Parameters<typeof counted>[1]; onClear: () => void; children: ReactNode }) {
  return (
    <>
      <span className="sr" role="status">{count > 0 && `${count} selected`}</span>
      {count > 0 && (
        <div className="selbar" role="group" aria-label="Selection">
          <b>{counted(count, unit)}</b>
          {children}
          <Button look="quiet" onClick={onClear}>Clear</Button>
        </div>
      )}
    </>
  );
}
