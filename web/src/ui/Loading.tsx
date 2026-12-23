import "./Loading.css";

import { type Query, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useState } from "react";

import { Button } from "./Button";
import { Note } from "./Note";

/*
 * Grey shapes in the size of what is coming, so nothing moves when it is there. They show after 150 ms: a fast answer
 * does not flash. After 15 s somebody can ask again. Only where there is nothing to show yet; old content stays while newer loads. The words are for
 * screen readers.
 */

const TOO_LONG_MS = 15_000;

function Waiting({ label, children }: { label: string; children: ReactNode }) {
  const client = useQueryClient();
  const [isLong, setIsLong] = useState(false);
  useEffect(() => {
    if (isLong) return;
    const timer = setTimeout(() => setIsLong(true), TOO_LONG_MS);
    return () => clearTimeout(timer);
  }, [isLong]);
  if (isLong) {
    const again = () => {
      setIsLong(false);
      const missing = { type: "active", predicate: ({ state }: Query) => state.data === undefined } as const;
      void client.cancelQueries(missing).then(() => client.refetchQueries(missing)); // the first request may hang
    };
    return (
      <div role="status">
        <Note kind="warn" action={<Button small onClick={again}>Try again</Button>}>This could not be loaded yet. Nothing is lost.</Note>
      </div>
    );
  }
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

/** For a wall of `CardTile`s. `code`: they stand for printings, which have one line more. */
export function LoadingWall({ label = "Loading the cards", count = 24, code = false }: { label?: string; count?: number; code?: boolean }) {
  return (
    <Waiting label={label}>
      <div className="wall loading-wall" aria-hidden="true">
        {several(count, (tile) => <div key={tile}><span className="bone bone--card" /><span className="bone" /><span className="bone bone--short" />{code && <span className="bone bone--short" />}</div>)}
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
