import "./SelectionBar.css";

import type { ReactNode, RefCallback } from "react";

import { Button } from "./Button";
import { counted } from "./Figures";
import { Icon } from "./Icon";

interface SelectionBarProps {
  count: number;
  unit?: Parameters<typeof counted>[1];
  /** Beside the number, e.g. how many of them are not in sight. */
  note?: string | undefined;
  /** Opens what is selected. */
  onOpen?: () => void;
  onClear: () => void;
  /** What to do while nothing is ticked. With it the bar is there from the start; `start` are its buttons then. */
  hint?: string;
  start?: ReactNode;
  children: ReactNode;
}

/**
 * Messages stand above the bar, however many lines it has and wherever it stands: see `.msgs`. On a short page it is not
 * stuck to the bottom but stands higher, after the content.
 */
const makeRoom: RefCallback<HTMLElement> = (bar) => {
  const { style } = document.documentElement;
  const look = () => {
    style.setProperty("--selbar", `${bar!.offsetHeight + 10}px`);
    style.setProperty("--selbar-top", `${Math.round(window.innerHeight - bar!.getBoundingClientRect().top) + 10}px`);
  };
  // The body changes its height when what stands above the bar does.
  const observer = new ResizeObserver(look);
  observer.observe(bar!);
  observer.observe(document.body);
  window.addEventListener("scroll", look, { passive: true });
  window.addEventListener("resize", look);
  return () => {
    observer.disconnect();
    window.removeEventListener("scroll", look);
    window.removeEventListener("resize", look);
    style.removeProperty("--selbar");
    style.removeProperty("--selbar-top");
  };
};

/** What can be done with the ticked rows. Stays in view at the bottom. */
export function SelectionBar({ count, unit = "card", note, onOpen, onClear, hint, start, children }: SelectionBarProps) {
  return (
    <>
      <span className="sr" role="status">{count > 0 ? [`${count} selected`, note].filter(Boolean).join(", ") : hint}</span>
      {(count > 0 || hint) && (
        <div className="selbar" ref={makeRoom} role="group" aria-label="Selection">
          {count > 0 && onOpen
            ? <button type="button" className="selbar-open" aria-haspopup="dialog" data-tip="Show what is selected" onClick={onOpen}><b>{counted(count, unit)}</b>{note && <small>{note}</small>}<Icon name="up" /></button>
            : <b>{count > 0 ? counted(count, unit) : hint}</b>}
          {count > 0 ? <>{children}<Button look="quiet" onClick={onClear}>Clear</Button></> : start}
        </div>
      )}
    </>
  );
}
