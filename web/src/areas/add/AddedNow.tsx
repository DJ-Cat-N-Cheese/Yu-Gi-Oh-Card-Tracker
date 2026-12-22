import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import { keyOf } from "../../data/collectionChange";
import { useUndoEntry } from "../../data/lastUndo";
import type { Library } from "../../data/library";
import { overviewQuery } from "../../data/rowPicture";
import { Button } from "../../ui/Button";
import { KeptList } from "../../ui/keptPlaces";
import { LargePicture } from "../../ui/LargePicture";
import { MenuButton } from "../../ui/Menu";
import { RightClick } from "../../ui/RightClick";
import { type Added, forgetAdded } from "./added";
import { type Lines, takeFrom } from "./lines";
import { StackLine } from "./StackLine";

export interface AddedLine {
  key: string;
  stack: number;
  before: number;
}

/** What was added and is still there, the last one first. */
export function addedLines(library: Library, added: Added): { lines: AddedLine[]; copies: number } {
  const { collection, stacks } = library;
  if (!collection || added.size === 0) return { lines: [], copies: 0 };
  const stackOf = new Map(collection.entries.card_id.map((_, stack) => [keyOf(collection, stack), stack]));
  const lines = [...added].toReversed().flatMap(([key, before]) => {
    const stack = stackOf.get(key);
    return stack !== undefined && stacks.quantity[stack]! > before ? [{ key, stack, before }] : [];
  });
  return { lines, copies: lines.reduce((sum, { stack, before }) => sum + stacks.quantity[stack]! - before, 0) };
}

const AT_ONCE = 30;

/** Right after adding: the number can be put right, and a wrong card taken out again. `lifts`: also by dragging it away. */
export function AddedNow({ library, file, added, lines: known, lifts = false }: { library: Library; file: string; added: Added; lines: Lines; lifts?: boolean }) {
  const { lines } = useMemo(() => addedLines(library, added), [library, added]);
  const overview = useQuery(overviewQuery).data;
  const [all, setAll] = useState(false);
  return (
    <div className="add-now"><RightClick run={takeFrom(known)}><LargePicture>
      <KeptList
        label="Added now"
        empty={<p className="small">Nothing yet. Tap a card to add a copy.</p>}
        count={all ? lines.length : Math.min(lines.length, AT_ONCE)}
        keyAt={(index) => lines[index]!.key}
        render={(index) => {
          const { key, stack, before } = lines[index]!;
          return <StackLine key={`${file} ${key}`} library={library} overview={overview} file={file} stack={stack} line={key} lines={known} lifts={lifts} before={before} />;
        }}
      />
      {!all && lines.length > AT_ONCE && <Button small look="quiet" onClick={() => setAll(true)}>Show all {lines.length}</Button>}
    </LargePicture></RightClick></div>
  );
}

export function AddedMenu({ file, empty }: { file: string; empty: boolean }) {
  const undo = useUndoEntry();
  return <MenuButton label="Added now" icon="more" entries={[undo, { label: "Start a new list", hint: "The cards stay in the collection", icon: "check", disabled: empty, onSelect: () => forgetAdded(file) }]} />;
}
