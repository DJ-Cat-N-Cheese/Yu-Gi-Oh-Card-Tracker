import "./SelectionBar.css";

import type { ReactNode, RefCallback } from "react";

import { Button } from "./Button";
import { counted } from "./Figures";

interface SelectionBarProps {
  count: number;
  unit?: Parameters<typeof counted>[1];
  onClear: () => void;
  /** What to do while nothing is ticked. With it the bar is there from the start; `start` are its buttons then. */
  hint?: string;
  start?: ReactNode;
  children: ReactNode;
}

/** Messages stand above the bar, however many lines it has: see `.msgs`. */
const makeRoom: RefCallback<HTMLElement> = (bar) => {
  const { style } = document.documentElement;
  const observer = new ResizeObserver(() => style.setProperty("--selbar", `${bar!.offsetHeight + 10}px`));
  observer.observe(bar!);
  return () => {
    observer.disconnect();
    style.removeProperty("--selbar");
  };
};

/** What can be done with the ticked rows. Stays in view at the bottom. */
export function SelectionBar({ count, unit = "card", onClear, hint, start, children }: SelectionBarProps) {
  return (
    <>
      <span className="sr" role="status">{count > 0 ? `${count} selected` : hint}</span>
      {(count > 0 || hint) && (
        <div className="selbar" ref={makeRoom} role="group" aria-label="Selection">
          <b>{count > 0 ? counted(count, unit) : hint}</b>
          {count > 0 ? <>{children}<Button look="quiet" onClick={onClear}>Clear</Button></> : start}
        </div>
      )}
    </>
  );
}
