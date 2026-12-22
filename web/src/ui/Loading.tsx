import "./Loading.css";

import type { ReactNode } from "react";

/*
 * Grey shapes in the size of what is coming, so nothing moves when it is there. They show after 150 ms: a fast answer
 * does not flash. Only where there is nothing to show yet; old content stays while newer loads. The words are for
 * screen readers.
 */

function Waiting({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="loading" role="status">
      <span className="sr">{label}</span>
      {children}
      <small className="loading-long">Still loading</small>
    </div>
  );
}

const several = (count: number, shape: (index: number) => ReactNode) => Array.from({ length: count }, (_, index) => shape(index));

export function Loading({ lines = 3, label = "Loading" }: { lines?: number; label?: string }) {
  return <Waiting label={label}>{several(lines, (line) => <span key={line} className="bone" aria-hidden="true" />)}</Waiting>;
}

/** For a wall of `CardTile`s. */
export function LoadingWall({ label = "Loading the cards", count = 24 }: { label?: string; count?: number }) {
  return (
    <Waiting label={label}>
      <div className="wall loading-wall" aria-hidden="true">
        {several(count, (tile) => <div key={tile}><span className="bone bone--card" /><span className="bone" /><span className="bone bone--short" /></div>)}
      </div>
    </Waiting>
  );
}

/** For a list of `Row`s. */
export function LoadingRows({ label = "Loading the list", count = 8 }: { label?: string; count?: number }) {
  return (
    <Waiting label={label}>
      <div aria-hidden="true">
        {several(count, (row) => <div key={row} className="loading-row"><span className="bone bone--thumb" /><span><span className="bone" /><span className="bone bone--short" /></span><span className="bone bone--number" /></div>)}
      </div>
    </Waiting>
  );
}

/** For one large part of known size, e.g. a figure, a toolbar or the picture of a card. */
export function Bone({ className }: { className: string }) {
  return <span className={`bone bone--late ${className}`} aria-hidden="true" />;
}
