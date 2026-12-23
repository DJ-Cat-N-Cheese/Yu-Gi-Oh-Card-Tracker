import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import { keyOf } from "../../data/collectionChange";
import { useUndoEntry } from "../../data/lastUndo";
import type { Library } from "../../data/library";
import { overviewQuery } from "../../data/rowPicture";
import { Button } from "../../ui/Button";
import { KeptList } from "../../ui/keptPlaces";
import { MenuButton } from "../../ui/Menu";
import { RightClick } from "../../ui/RightClick";
import { type Added, forgetAdded, type Touched } from "./added";
import { type Lines, takeFrom } from "./lines";
import { GoneLine, StackLine } from "./StackLine";
import { signed } from "../../ui/Stepper";
import { CardSummaries } from "../../ui/summary/CardSummaries";

export interface AddedLine {
  key: string;
  /** Undefined if no copy is left. */
  stack: number | undefined;
  was: Touched;
  /** So many more than before, or less. */
  change: number;
}

/** What is different now, the last change first: what came, and what went. */
export function addedLines(library: Library, added: Added): { came: AddedLine[]; went: AddedLine[]; added: number; removed: number } {
  const { collection, stacks } = library;
  const stackOf = new Map(collection && added.size > 0 ? collection.entries.card_id.map((_, stack) => [keyOf(collection, stack), stack]) : []);
  const lines = !collection ? [] : [...added].toReversed().map(([key, was]): AddedLine => {
    const stack = stackOf.get(key);
    return { key, stack, was, change: (stack === undefined ? 0 : stacks.quantity[stack]!) - was.before };
  });
  const sum = (some: AddedLine[]) => some.reduce((all, { change }) => all + Math.abs(change), 0);
  const came = lines.filter(({ change }) => change > 0);
  const went = lines.filter(({ change }) => change < 0);
  return { came, went, added: sum(came), removed: sum(went) };
}

const AT_ONCE = 30;

interface AddedNowProps {
  library: Library;
  file: string;
  added: Added;
  lines: Lines;
  /** Copies that were taken out can be put back. */
  putBack: (line: AddedLine, out: number) => void;
  /** How many of a stack that is gone are out, with what is on its way back: `−2`. */
  stillOut: (was: Touched) => number;
  /** How many of a stack that is there again are still on their way. */
  comingBack: (was: Touched) => number;
  /** Also by dragging. */
  lifts?: boolean;
}

/** Right after a change: every number can be put right, in both directions. */
export function AddedNow({ library, added, ...rest }: AddedNowProps) {
  const { came, went, ...sums } = useMemo(() => addedLines(library, added), [library, added]);
  return (
    <div className="add-now"><RightClick run={takeFrom(rest.lines)}><CardSummaries library={library}>
      <Part {...rest} library={library} kind="added" lines={came} known={rest.lines} sum={sums.added} />
      <Part {...rest} library={library} kind="removed" lines={went} known={rest.lines} sum={sums.removed} />
      {came.length + went.length === 0 && <p className="small">Nothing yet.</p>}
    </CardSummaries></RightClick></div>
  );
}

type PartProps = Omit<AddedNowProps, "added" | "lines"> & { kind: "added" | "removed"; lines: AddedLine[]; known: Lines; sum: number };

/** The list stays in the page while its last line is still saving, so it is there without lines too. */
function Part({ library, file, kind, lines, known, sum, putBack, stillOut, comingBack, lifts = false }: PartProps) {
  const overview = useQuery(overviewQuery).data;
  const [all, setAll] = useState(false);
  return (
    <section className={`add-part add-part--${kind}`} aria-label={kind === "added" ? "Added" : "Removed"}>
      {sum > 0 && <h3>{kind === "added" ? "Added" : "Removed"} <span>{signed(kind === "added" ? sum : -sum)} {sum === 1 ? "card" : "cards"}</span></h3>}
      <KeptList
        label={kind === "added" ? "Added now" : "Removed now"}
        empty={null}
        count={all ? lines.length : Math.min(lines.length, AT_ONCE)}
        keyAt={(index) => lines[index]!.key}
        render={(index) => {
          const line = lines[index]!;
          const { key, stack, was } = line;
          return stack === undefined
            ? <GoneLine key={`${file} ${key}`} library={library} overview={overview} was={was} out={stillOut(was)} onBack={(out) => putBack(line, out)} />
            : <StackLine key={`${file} ${key}`} library={library} overview={overview} file={file} stack={stack} line={key} lines={known} lifts={lifts} since={{ before: was.before, kind, coming: kind === "removed" ? comingBack(was) : 0 }} />;
        }}
      />
      {!all && lines.length > AT_ONCE && <Button small look="quiet" onClick={() => setAll(true)}>Show all {lines.length}</Button>}
    </section>
  );
}

export function AddedMenu({ file, empty }: { file: string; empty: boolean }) {
  const undo = useUndoEntry();
  return <MenuButton label="Changed now" icon="more" entries={[undo, { label: "Start a new list", hint: "Your collection stays as it is", icon: "check", disabled: empty, onSelect: () => forgetAdded(file) }]} />;
}
